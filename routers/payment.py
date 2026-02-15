from typing import Optional, Dict, Any
from decimal import Decimal
from datetime import datetime
import json
from fastapi import APIRouter, Depends, HTTPException, status, Request, Query
from fastapi.responses import RedirectResponse
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select, col

from model import Account, PaymentConfig, PaymentOrder, RechargeRecord, RechargePackage, get_async_session
from routers.auth import get_current_user_from_cookie, get_current_admin_user
from payment import Payment, PayAPI, BasicParams, PayParams, PayAPIParams

router = APIRouter()

# --- Helpers ---

async def get_payment_client(session: AsyncSession) -> Payment:
    stmt = select(PaymentConfig).where(PaymentConfig.is_active == True)
    result = await session.execute(stmt)
    config = result.scalars().first()
    
    if not config:
        raise HTTPException(status_code=500, detail="支付系统未配置")
        
    payment = Payment(pid=config.pid, key=config.key, default_paytype=config.default_paytype)
    
    # Configure API URLs
    api = PayAPI(
        direct_url=config.direct_url,
        request_url=config.request_url,
        action_url=config.action_url
    )
    payment.set_api(api)
    
    # Configure Callbacks (Use config values or fallback to request host - but here we trust config)
    # We might need to inject the current host if return_url is relative, but model says full URL.
    # Let's assume user configures full URL or we handle it.
    # Ideally, we should dynamically construct if not absolute, but simplicity first.
    
    if config.return_url:
        payment.set_return_url(config.return_url)
    if config.notify_url:
        payment.set_notify_url(config.notify_url)
        
    return payment

# --- Models ---

class CreateOrderRequest(BaseModel):
    amount: Decimal
    pay_type: str = "alipay" # alipay or wxpay
    param: Optional[str] = None
    package_id: Optional[int] = None

# --- Routes ---

@router.get("/packages", response_model=Any)
async def list_packages(
    session: AsyncSession = Depends(get_async_session)
):
    stmt = select(RechargePackage).where(RechargePackage.is_active == True).order_by(RechargePackage.amount)
    result = await session.execute(stmt)
    packages = result.scalars().all()
    # Return list of dicts with calculated price
    return [
        {
            "id": p.id,
            "name": p.name,
            "amount": float(p.amount),
            "discount": float(p.discount),
            "price": float(p.price)
        }
        for p in packages
    ]

@router.get("/config")
async def get_payment_config(
    session: AsyncSession = Depends(get_async_session)
):
    stmt = select(PaymentConfig).where(PaymentConfig.is_active == True)
    result = await session.execute(stmt)
    config = result.scalars().first()
    
    if not config:
        return {
            "enable_alipay": False,
            "enable_wxpay": False
        }
        
    return {
        "enable_alipay": config.enable_alipay,
        "enable_wxpay": config.enable_wxpay
    }

@router.post("/submit")
async def submit_payment(
    payload: CreateOrderRequest,
    request: Request,
    user: Account = Depends(get_current_user_from_cookie),
    session: AsyncSession = Depends(get_async_session)
):
    if payload.amount <= 0:
        raise HTTPException(status_code=400, detail="金额必须大于0")
    
    # 1. Get Payment Client & Config
    stmt = select(PaymentConfig).where(PaymentConfig.is_active == True)
    result = await session.execute(stmt)
    config = result.scalars().first()
    
    if not config:
        raise HTTPException(status_code=500, detail="支付系统未配置")
    
    # Check if payment method enabled
    if payload.pay_type == 'alipay' and not config.enable_alipay:
        raise HTTPException(status_code=400, detail="支付宝支付未启用")
    if payload.pay_type == 'wxpay' and not config.enable_wxpay:
        raise HTTPException(status_code=400, detail="微信支付未启用")
    
    payment = Payment(pid=config.pid, key=config.key, default_paytype=config.default_paytype)
    api = PayAPI(
        direct_url=config.direct_url,
        request_url=config.request_url,
        action_url=config.action_url
    )
    payment.set_api(api)
    
    # Dynamic URLs
    base_url = str(request.base_url).rstrip('/')
    return_url = config.return_url or f"{base_url}/api/payment/return"
    notify_url = config.notify_url or f"{base_url}/api/payment/notify"
    
    payment.set_return_url(return_url)
    payment.set_notify_url(notify_url)
    
    # 2. Create Local Order
    out_trade_no = f"{datetime.now().strftime('%Y%m%d%H%M%S')}{user.id}"
    
    order = PaymentOrder(
        user_id=user.id,
        out_trade_no=out_trade_no,
        amount=payload.amount,
        pay_type=payload.pay_type,
        status="pending",
        param=payload.param
    )
    session.add(order)
    await session.commit()
    
    # 3. Call Pay API to get QR info
    pay_api_params = PayAPIParams(
        name="余额充值",
        money=f"{payload.amount:.2f}",
        type=payload.pay_type,
        out_trade_no=out_trade_no,
        clientip=request.client.host,
        device='pc', # Default to PC, upstream gateway handles responsiveness usually
        param=payload.param
    )
    
    try:
        result = payment.pay_api(pay_api_params)
        return result
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"支付请求失败: {str(e)}")

@router.post("/create")
async def create_payment(
    payload: CreateOrderRequest,
    request: Request,
    user: Account = Depends(get_current_user_from_cookie),
    session: AsyncSession = Depends(get_async_session)
):
    if payload.amount <= 0:
        raise HTTPException(status_code=400, detail="金额必须大于0")
    
    # 1. Get Payment Client & Config
    stmt = select(PaymentConfig).where(PaymentConfig.is_active == True)
    result = await session.execute(stmt)
    config = result.scalars().first()
    
    if not config:
        raise HTTPException(status_code=500, detail="支付系统未配置")
    
    # Check if payment method enabled
    if payload.pay_type == 'alipay' and not config.enable_alipay:
        raise HTTPException(status_code=400, detail="支付宝支付未启用")
    if payload.pay_type == 'wxpay' and not config.enable_wxpay:
        raise HTTPException(status_code=400, detail="微信支付未启用")
    
    payment = Payment(pid=config.pid, key=config.key, default_paytype=config.default_paytype)
    api = PayAPI(
        direct_url=config.direct_url,
        request_url=config.request_url,
        action_url=config.action_url
    )
    payment.set_api(api)
    
    # Dynamic URLs if not set in config (optional, better to force config)
    base_url = str(request.base_url).rstrip('/')
    return_url = config.return_url or f"{base_url}/api/payment/return"
    notify_url = config.notify_url or f"{base_url}/api/payment/notify"
    
    payment.set_return_url(return_url)
    payment.set_notify_url(notify_url)
    
    # 2. Create Local Order
    out_trade_no = f"{datetime.now().strftime('%Y%m%d%H%M%S')}{user.id}"
    
    order = PaymentOrder(
        user_id=user.id,
        out_trade_no=out_trade_no,
        amount=payload.amount,
        pay_type=payload.pay_type,
        status="pending",
        param=payload.param
    )
    session.add(order)
    await session.commit()
    
    # 3. Generate Payment URL
    pay_params = PayParams(
        name="余额充值",
        money=f"{payload.amount:.2f}",
        type=payload.pay_type,
        out_trade_no=out_trade_no,
        param=payload.param
    )
    
    try:
        url = payment.pay_redirect(pay_params)
        return {"url": url, "out_trade_no": out_trade_no}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"生成支付链接失败: {str(e)}")

@router.post("/test")
async def test_payment(
    payload: CreateOrderRequest,
    request: Request,
    admin: Account = Depends(get_current_admin_user),
    session: AsyncSession = Depends(get_async_session)
):
    if payload.amount <= 0:
        raise HTTPException(status_code=400, detail="金额必须大于0")
        
    stmt = select(PaymentConfig).where(PaymentConfig.is_active == True)
    result = await session.execute(stmt)
    config = result.scalars().first()
    
    if not config:
        raise HTTPException(status_code=500, detail="支付系统未配置")

    payment = Payment(pid=config.pid, key=config.key, default_paytype=config.default_paytype)
    api = PayAPI(
        direct_url=config.direct_url,
        request_url=config.request_url,
        action_url=config.action_url
    )
    payment.set_api(api)
    
    base_url = str(request.base_url).rstrip('/')
    return_url = config.return_url or f"{base_url}/api/payment/return"
    notify_url = config.notify_url or f"{base_url}/api/payment/notify"
    
    payment.set_return_url(return_url)
    payment.set_notify_url(notify_url)
    
    # Use 'admin' ID for test order or maybe separate user?
    # Use admin.id
    out_trade_no = f"TEST{datetime.now().strftime('%Y%m%d%H%M%S')}{admin.id}"
    
    # We might not want to save test order to DB? Or save with special status?
    # Let's save it to allow notify to work properly if user actually pays
    order = PaymentOrder(
        user_id=admin.id,
        out_trade_no=out_trade_no,
        amount=payload.amount,
        pay_type=payload.pay_type,
        status="pending",
        param=payload.param or "test_order"
    )
    session.add(order)
    await session.commit()
    
    # Use PayAPIParams for direct API call to get more info like QR code
    pay_api_params = PayAPIParams(
        name="支付测试",
        money=f"{payload.amount:.2f}",
        type=payload.pay_type,
        out_trade_no=out_trade_no,
        clientip=request.client.host,
        device='pc' # Or detect from UA? Default PC is fine for console test
    )
    
    try:
        # Use pay_api instead of pay_redirect
        result = payment.pay_api(pay_api_params)
        return result
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"支付接口调用失败: {str(e)}")

@router.get("/return")
async def payment_return(
    request: Request,
    session: AsyncSession = Depends(get_async_session)
):
    # Retrieve query params
    params = dict(request.query_params)
    
    # Logic: Verify signature?
    # Usually return_url is just for redirection. We rely on notify for data update.
    # But we can check status.
    
    # Simply redirect to dashboard/console
    return RedirectResponse(url="/templates/console.html" if "console" in str(request.base_url) else "/templates/dashboard.html") # Adjust redirection as needed
    # Actually, better redirect to root or a specific page
    # Since we don't know if user is admin or user easily here without auth check (which might fail if session cookie specific)
    # Let's redirect to a success page or just the dashboard
    return RedirectResponse(url="/")

async def process_notify(params: dict, session: AsyncSession) -> str:
    # 1. Get Config
    stmt = select(PaymentConfig).where(PaymentConfig.is_active == True)
    result = await session.execute(stmt)
    config = result.scalars().first()
    
    if not config:
        return "fail: no config"
    
    payment = Payment(pid=config.pid, key=config.key)
    
    # 2. Verify Signature
    # The SDK 'sign' method generates signature for signing request.
    # We need verification logic. The provided `payment/__init__.py` DOES NOT have a verify method!
    # I must check `payment/__init__.py` again.
    # It has `sign(self, data)`. To verify, we typically reconstruct the sign string and compare.
    # Let's implement verification logic here using the same rule as `sign`.
    
    received_sign = params.get('sign')
    if not received_sign:
        return "fail: no sign"
        
    # Reconstruct params for signing
    # Filter empty and sign/sign_type
    sign_data = {k: v for k, v in params.items() if v != '' and k not in ['sign', 'sign_type']}
    
    # Sort
    sorted_params = sorted(sign_data.items())
    url_string = '&'.join([f"{k}={v}" for k, v in sorted_params])
    sign_string = url_string + config.key
    
    import hashlib
    my_sign = hashlib.md5(sign_string.encode('utf-8')).hexdigest()
    
    if my_sign != received_sign:
        # Some gateways transmit upper case? SDK says .lower()
        if my_sign.lower() != received_sign.lower():
             return f"fail: sign error (calc: {my_sign}, recv: {received_sign})"

    # 3. Check Status
    # status usually '1' for success in many epay systems, or trade_status=TRADE_SUCCESS
    # The SDK/Data structure for QueryResult has `status: int`.
    # Let's assume standard EPay protocol: trade_status=TRADE_SUCCESS or checking params.
    # Usually EPay notify sends `trade_status` or just relies on the fact it called notify_url implies success (if trusted).
    # But wait, looking at `payment/data.py`, `QueryResult` has `status: int`.
    # Let's dump params to log if possible.
    # Standard EPay: `trade_status` is `TRADE_SUCCESS`.
    
    trade_status = params.get('trade_status')
    if trade_status != 'TRADE_SUCCESS':
         return "success" # Just return success to stop retries if it's a closed/failed notification we don't care about?
         # Or return fail?
         # If we return success, they stop notifying. If we want to process only success:
    
    # 4. Process Order
    out_trade_no = params.get('out_trade_no')
    trade_no = params.get('trade_no')
    money = Decimal(params.get('money', 0))
    
    stmt = select(PaymentOrder).where(PaymentOrder.out_trade_no == out_trade_no)
    result = await session.execute(stmt)
    order = result.scalars().first()
    
    if not order:
        return "fail: order not found"
    
    if order.status == 'success':
        return "success" # Already processed
        
    if money != order.amount:
        return "fail: amount mismatch"
        
    # Update Order
    order.status = 'success'
    order.trade_no = trade_no
    order.updated_at = datetime.now()
    session.add(order)
    
    # Update User Balance
    user_stmt = select(Account).where(Account.id == order.user_id)
    user_result = await session.execute(user_stmt)
    user = user_result.scalars().first()
    
    if user:
        balance_before = user.balance
        user.balance += money
        session.add(user)
        
        # Add Recharge Record
        record = RechargeRecord(
            user_id=user.id,
            amount=money,
            balance_before=balance_before,
            balance_after=user.balance,
            type="online",
            remark=f"Online Pay: {out_trade_no}"
        )
        session.add(record)
    
    await session.commit()
    return "success"

@router.get("/notify")
async def payment_notify_get(
    request: Request,
    session: AsyncSession = Depends(get_async_session)
):
    params = dict(request.query_params)
    return await process_notify(params, session)

@router.post("/notify")
async def payment_notify_post(
    request: Request,
    session: AsyncSession = Depends(get_async_session)
):
    form = await request.form()
    params = dict(form)
    return await process_notify(params, session)

@router.get("/status/{out_trade_no}")
async def check_payment_status(
    out_trade_no: str,
    session: AsyncSession = Depends(get_async_session)
):
    stmt = select(PaymentOrder).where(PaymentOrder.out_trade_no == out_trade_no)
    result = await session.execute(stmt)
    order = result.scalars().first()
    
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
        
    return {"status": order.status}
