from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from database import get_db
from crud import (
    create_document, get_document, get_all_documents,
    update_document, delete_document, query_documents
)
from models import UserCreate, UserUpdate, AddressCreate, AddressUpdate, get_password_hash, verify_password, LoginRequest


@asynccontextmanager
async def lifespan(app: FastAPI):
    get_db()
    yield

app = FastAPI(title="Hybrid Cloud App API", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/")
def read_root():
    return {"message": "Backend is running", "database": "Firestore"}

@app.get("/health")
def health_check():
    return {"status": "ok"}


# ── Auth ───────────────────────────────────────────────────────────────────────

@app.post("/auth/login")
def login(data: LoginRequest):
    """
    Login with email or phone number + password.
    Tries email match first, falls back to phone match.
    """
    identifier = data.identifier.strip()

    # Try email match
    users = query_documents("users", "email", "==", identifier)

    # Fallback: try phone
    if not users:
        users = query_documents("users", "phone", "==", identifier)

    if not users:
        raise HTTPException(status_code=401, detail="Invalid credentials")

    user = users[0]
    hashed = user.get("hashedPassword", "")

    if not hashed or not verify_password(data.password, hashed):
        raise HTTPException(status_code=401, detail="Invalid credentials")

    # If login is successful here, it means they are using their old Firestore password.
    # To keep things seamless, if they don't have a Firebase Auth account yet,
    # let's create it for them in the background so they are migrated.
    from firebase_admin import auth as fb_auth
    email = user.get("email", "").strip().lower()
    if email:
        try:
            fb_auth.get_user_by_email(email)
        except fb_auth.UserNotFoundError:
            try:
                # Migrate user to Firebase Auth with their current working password
                fb_auth.create_user(email=email, password=data.password, email_verified=True)
            except Exception as e:
                print(f"Warning: could not migrate user {email} to FB Auth during login: {e}")

    # Return user without the hashed password
    safe_user = {k: v for k, v in user.items() if k != "hashedPassword"}
    return {"message": "Login successful", "user": safe_user}

@app.post("/auth/get-login-type")
def get_login_type(body: dict):
    """
    Returns 'firebase' if the user has a Firebase Auth account, otherwise 'firestore'.
    This tells the frontend NOT to fall back to the Firestore DB if Firebase Auth fails
    (which prevents using an old password after a reset).
    """
    from firebase_admin import auth as fb_auth
    email = (body.get("email") or "").strip().lower()
    if not email:
        return {"type": "firestore"}
    try:
        fb_auth.get_user_by_email(email)
        return {"type": "firebase"}
    except:
        return {"type": "firestore"}

@app.post("/auth/login-firebase")
def login_firebase(body: dict):
    """
    Log in using a Firebase Auth ID token.
    Crucially, it also accepts a 'password' field to sync the newly verified
    Firebase Auth password back into the Firestore DB, ensuring our custom backend
    always has the latest hashed password.
    """
    from firebase_admin import auth as fb_auth
    from models import get_password_hash
    
    id_token = body.get("idToken")
    password = body.get("password")
    
    if not id_token:
        raise HTTPException(status_code=400, detail="idToken is required")

    try:
        decoded = fb_auth.verify_id_token(id_token)
        email = decoded.get("email")
    except Exception as e:
        raise HTTPException(status_code=401, detail="Invalid Firebase token")

    if not email:
        raise HTTPException(status_code=401, detail="Token contains no email")

    users = query_documents("users", "email", "==", email)
    if not users:
        raise HTTPException(status_code=404, detail="User not found in database")

    user = users[0]
    
    # Sync the password if provided (this happens when user logs in with new reset password)
    if password:
        hashed = get_password_hash(password)
        update_document("users", user["id"], {
            "hashedPassword": hashed,
            "updatedAt": datetime.now(timezone.utc).isoformat()
        })

    safe_user = {k: v for k, v in user.items() if k != "hashedPassword"}
    return {"message": "Login successful", "user": safe_user}


@app.post("/auth/ensure-firebase-user")
def ensure_firebase_user(body: dict):
    """
    Ensures a Firebase Authentication user exists for a given email.
    Called before sending a password-reset email from the client,
    to support accounts that were created before Firebase Auth was enabled.

    Security: always returns 200 regardless of whether the email exists
    in Firestore, to prevent email enumeration.
    """
    from firebase_admin import auth as fb_auth

    email = (body.get("email") or "").strip().lower()
    if not email:
        raise HTTPException(status_code=422, detail="Email is required")

    # Only provision Firebase Auth user if email exists in our Firestore DB
    users = query_documents("users", "email", "==", email)
    if not users:
        # Generic response — don't reveal whether email exists
        return {"status": "ok"}

    try:
        fb_auth.get_user_by_email(email)
        # Firebase Auth user already exists — nothing to do
    except fb_auth.UserNotFoundError:
        # Create a Firebase Auth record for this existing Firestore user
        # (no password set — they'll reset it via the email link)
        fb_auth.create_user(email=email)
    except Exception as e:
        # Log but don't expose internal errors
        print(f"⚠️ ensure_firebase_user error for {email}: {e}")

    return {"status": "ok"}



# ── Banners ───────────────────────────────────────────────────────────────────

@app.get("/banners")
def list_banners():
    banners = get_all_documents("banners")
    return sorted(banners, key=lambda x: x.get("order", 0))

@app.post("/banners", status_code=201)
def create_banner(data: dict):
    doc_id = create_document("banners", data)
    return {"id": doc_id, **data}

@app.put("/banners/{banner_id}")
def update_banner(banner_id: str, data: dict):
    if not get_document("banners", banner_id):
        raise HTTPException(status_code=404, detail="Banner not found")
    update_document("banners", banner_id, data)
    return {"id": banner_id, **data}

@app.delete("/banners/{banner_id}")
def delete_banner(banner_id: str):
    if not get_document("banners", banner_id):
        raise HTTPException(status_code=404, detail="Banner not found")
    delete_document("banners", banner_id)
    return {"message": "Banner deleted"}

# ── Categories ────────────────────────────────────────────────────────────────

@app.get("/categories")
def list_categories():
    cats = get_all_documents("categories")
    return sorted(cats, key=lambda x: x.get("order", 0))

@app.get("/categories/{category_id}")
def get_category(category_id: str):
    cat = get_document("categories", category_id)
    if not cat:
        raise HTTPException(status_code=404, detail="Category not found")
    return cat

@app.post("/categories")
def create_category(data: dict):
    doc_id = create_document("categories", data)
    return {"id": doc_id, **data}

@app.put("/categories/{category_id}")
def update_category(category_id: str, data: dict):
    if not get_document("categories", category_id):
        raise HTTPException(status_code=404, detail="Category not found")
    update_document("categories", category_id, data)
    return {"id": category_id, **data}

@app.delete("/categories/{category_id}")
def delete_category(category_id: str):
    if not get_document("categories", category_id):
        raise HTTPException(status_code=404, detail="Category not found")
    delete_document("categories", category_id)
    return {"message": "Category deleted"}


# ── Products ──────────────────────────────────────────────────────────────────

@app.get("/products")
def list_products(category: str = None):
    products = get_all_documents("products")
    if category:
        def match_category(p):
            target = category.lower()
            cats = p.get("categories")
            if isinstance(cats, list):
                return any(c.lower() == target for c in cats)
            return p.get("category", "").lower() == target
        products = [p for p in products if match_category(p)]
    return products

@app.get("/products/search")
def search_products(q: str = ""):
    """Search products by name or description (case-insensitive)."""
    all_products = get_all_documents("products")
    if not q.strip():
        return all_products
    query = q.strip().lower()
    return [
        p for p in all_products
        if query in p.get("name", "").lower()
        or query in p.get("description", "").lower()
    ]

@app.get("/products/{product_id}")
def get_product(product_id: str):
    product = get_document("products", product_id)
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    return product

@app.delete("/products/{product_id}")
def delete_product(product_id: str):
    if not get_document("products", product_id):
        raise HTTPException(status_code=404, detail="Product not found")
    delete_document("products", product_id)
    return {"message": "Product deleted"}

@app.post("/products")
def create_product(data: dict):
    doc_id = create_document("products", data)
    return {"id": doc_id, **data}

@app.put("/products/{product_id}")
def update_product(product_id: str, data: dict):
    success = update_document("products", product_id, data)
    if not success:
        raise HTTPException(status_code=404, detail="Product not found")
    return {"id": product_id, **data}

@app.delete("/products/{product_id}")
def delete_product(product_id: str):
    success = delete_document("products", product_id)
    if not success:
        raise HTTPException(status_code=404, detail="Product not found")
    return {"message": "Product deleted"}


# ── Users ─────────────────────────────────────────────────────────────────────

def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@app.get("/users")
def list_users():
    return get_all_documents("users")


@app.get("/users/{user_id}")
def get_user(user_id: str):
    user = get_document("users", user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    return user


@app.post("/users", status_code=201)
def create_user(data: UserCreate):
    # Duplicate email check
    if query_documents("users", "email", "==", data.email):
        raise HTTPException(status_code=409, detail="An account with this email already exists.")
    # Duplicate phone check
    phone_full = data.phone if data.phone.startswith("+") else f"+91-{data.phone}"
    if query_documents("users", "phone", "==", phone_full):
        raise HTTPException(status_code=409, detail="An account with this phone number already exists.")

    payload = data.model_dump()
    # Hash password; never store plaintext
    raw_password = payload.pop("password")
    payload["hashedPassword"] = get_password_hash(raw_password)
    payload["primaryAddressId"] = None
    payload["createdAt"] = _now()
    payload["updatedAt"] = _now()
    doc_id = create_document("users", payload)
    # Return without the hashed password
    payload.pop("hashedPassword")
    return {"id": doc_id, **payload}


@app.put("/users/{user_id}")
def update_user(user_id: str, data: UserUpdate):
    user = get_document("users", user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    patch = {k: v for k, v in data.model_dump().items() if v is not None}
    patch["updatedAt"] = _now()
    update_document("users", user_id, patch)
    return {**user, **patch}


@app.delete("/users/{user_id}")
def delete_user(user_id: str):
    if not get_document("users", user_id):
        raise HTTPException(status_code=404, detail="User not found")
    # Remove all addresses belonging to this user
    for addr in query_documents("addresses", "userId", "==", user_id):
        delete_document("addresses", addr["id"])
    delete_document("users", user_id)
    return {"message": "User deleted"}


# ── Addresses ─────────────────────────────────────────────────────────────────

@app.get("/users/{user_id}/addresses")
def list_user_addresses(user_id: str):
    if not get_document("users", user_id):
        raise HTTPException(status_code=404, detail="User not found")
    return query_documents("addresses", "userId", "==", user_id)


@app.post("/users/{user_id}/addresses", status_code=201)
def create_address(user_id: str, data: AddressCreate):
    if not get_document("users", user_id):
        raise HTTPException(status_code=404, detail="User not found")

    existing = query_documents("addresses", "userId", "==", user_id)

    # First address automatically becomes primary
    is_primary = data.isPrimary or len(existing) == 0

    # If this should be primary, demote all existing ones first
    if is_primary:
        for addr in existing:
            update_document("addresses", addr["id"], {"isPrimary": False})

    payload = data.model_dump()
    payload["userId"] = user_id
    payload["isPrimary"] = is_primary
    payload["createdAt"] = _now()

    addr_id = create_document("addresses", payload)

    if is_primary:
        update_document("users", user_id, {"primaryAddressId": addr_id, "updatedAt": _now()})

    return {"id": addr_id, **payload}


@app.get("/addresses/{address_id}")
def get_address(address_id: str):
    addr = get_document("addresses", address_id)
    if not addr:
        raise HTTPException(status_code=404, detail="Address not found")
    return addr


@app.put("/addresses/{address_id}")
def update_address(address_id: str, data: AddressUpdate):
    addr = get_document("addresses", address_id)
    if not addr:
        raise HTTPException(status_code=404, detail="Address not found")
    patch = {k: v for k, v in data.model_dump().items() if v is not None}
    update_document("addresses", address_id, patch)
    return {**addr, **patch}


@app.delete("/addresses/{address_id}")
def delete_address(address_id: str):
    addr = get_document("addresses", address_id)
    if not addr:
        raise HTTPException(status_code=404, detail="Address not found")
    delete_document("addresses", address_id)
    # If deleted was primary, clear user's primaryAddressId
    if addr.get("isPrimary"):
        update_document("users", addr["userId"], {"primaryAddressId": None, "updatedAt": _now()})
    return {"message": "Address deleted"}


@app.put("/users/{user_id}/addresses/{address_id}/set-primary")
def set_primary_address(user_id: str, address_id: str):
    if not get_document("users", user_id):
        raise HTTPException(status_code=404, detail="User not found")
    addr = get_document("addresses", address_id)
    if not addr or addr.get("userId") != user_id:
        raise HTTPException(status_code=404, detail="Address not found for this user")

    # Demote all other addresses
    for a in query_documents("addresses", "userId", "==", user_id):
        if a["id"] != address_id:
            update_document("addresses", a["id"], {"isPrimary": False})

    # Promote this one
    update_document("addresses", address_id, {"isPrimary": True})
    update_document("users", user_id, {"primaryAddressId": address_id, "updatedAt": _now()})
    return {"message": "Primary address updated", "primaryAddressId": address_id}


# ── Address deduplication (admin utility) ─────────────────────────────────────

@app.post("/admin/dedup-addresses")
def dedup_all_addresses():
    """
    One-shot cleanup: for every user, remove duplicate addresses that share
    the same normalised street + city + zipCode, keeping the oldest one.
    Returns a summary of how many were removed.
    """
    all_addresses = get_all_documents("addresses")

    # Group by userId
    by_user: dict = {}
    for a in all_addresses:
        uid = a.get("userId")
        if uid:
            by_user.setdefault(uid, []).append(a)

    removed = 0
    for uid, addrs in by_user.items():
        # Sort oldest first so we keep the original
        addrs.sort(key=lambda x: x.get("createdAt", ""))
        seen: set = set()
        for a in addrs:
            key = (
                a.get("street", "").strip().lower(),
                a.get("city",   "").strip().lower(),
                a.get("zipCode","").strip(),
            )
            if key in seen:
                delete_document("addresses", a["id"])
                removed += 1
            else:
                seen.add(key)

    return {"message": f"Deduplication complete. Removed {removed} duplicate address(es)."}


@app.post("/users/{user_id}/addresses/dedup")
def dedup_user_addresses(user_id: str):
    """Remove duplicate addresses for a single user."""
    if not get_document("users", user_id):
        raise HTTPException(status_code=404, detail="User not found")

    addrs = query_documents("addresses", "userId", "==", user_id)
    addrs.sort(key=lambda x: x.get("createdAt", ""))

    seen: set = set()
    removed = 0
    for a in addrs:
        key = (
            a.get("street", "").strip().lower(),
            a.get("city",   "").strip().lower(),
            a.get("zipCode","").strip(),
        )
        if key in seen:
            delete_document("addresses", a["id"])
            removed += 1
        else:
            seen.add(key)

    return {"userId": user_id, "removed": removed}


# ── Orders ─────────────────────────────────────────────────────────────────────

@app.get("/orders/user/{user_id}")
def get_orders_for_user(user_id: str):
    """Return all orders for a given user, newest first."""
    orders = query_documents("orders", "userId", "==", user_id)
    orders.sort(key=lambda o: o.get("createdAt", ""), reverse=True)
    return orders


@app.get("/orders/{order_id}")
def get_order(order_id: str):
    order = get_document("orders", order_id)
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    return order


# ── Admin endpoints ────────────────────────────────────────────────────────────

@app.get("/admin/orders")
def admin_list_orders(date: str = None):
    """
    Return all orders (all users).  Optionally filter by date (YYYY-MM-DD).
    Orders are returned newest-first.
    """
    orders = get_all_documents("orders")
    if date:
        orders = [
            o for o in orders
            if isinstance(o.get("createdAt"), str) and o["createdAt"].startswith(date)
        ]
    orders.sort(key=lambda o: o.get("createdAt", ""), reverse=True)
    return orders


# ── Cashfree ──────────────────────────────────────────────────────────────────
import os, json, re
from dotenv import load_dotenv
load_dotenv()

from cashfree_pg.api_client import Cashfree
from cashfree_pg.models.create_order_request import CreateOrderRequest
from cashfree_pg.models.customer_details import CustomerDetails
from cashfree_pg.models.order_meta import OrderMeta
from models import CashfreeOrderRequest
from fastapi.responses import RedirectResponse

_CF_APP_ID     = os.getenv("CASHFREE_APP_ID", "")
_CF_SECRET     = os.getenv("CASHFREE_SECRET_KEY", "")
_CF_ENV        = os.getenv("CASHFREE_ENV", "production")

# Cashfree SDK v6: environment is passed to the constructor, not set as class attrs
_CF_ENVIRONMENT = Cashfree.PRODUCTION if _CF_ENV == "production" else Cashfree.SANDBOX

def _cf_client():
    """Return a configured Cashfree client instance (v6 SDK)."""
    return Cashfree(
        XEnvironment=_CF_ENVIRONMENT,
        XClientId=_CF_APP_ID,
        XClientSecret=_CF_SECRET,
    )


@app.post("/cashfree/create-order")
def cashfree_create_order(body: CashfreeOrderRequest):
    """
    Creates a Cashfree order and returns orderId + paymentSessionId.
    The frontend uses paymentSessionId to open the Drop-In checkout.
    """
    import uuid as _cf_uuid
    try:
        merchant_order_id = f"JASMINE-CF-{_cf_uuid.uuid4().hex[:12].upper()}"

        # Clean phone: Cashfree expects exactly 10 digits (no +91, no hyphens/spaces)
        raw_phone = re.sub(r"\D", "", body.phone or "")
        clean_phone = raw_phone[-10:] if len(raw_phone) >= 10 else raw_phone.rjust(10, "9")

        # Clean customer_id: alphanumeric only, 3-50 chars
        raw_cust_id = re.sub(r"[^a-zA-Z0-9]", "", body.userId or f"guest{_cf_uuid.uuid4().hex[:8]}")
        clean_cust_id = raw_cust_id if len(raw_cust_id) >= 3 else f"usr{raw_cust_id}"
        clean_cust_id = clean_cust_id[:50]

        # Clean name: minimum 3 chars
        clean_name = (body.name or "Customer").strip()
        if len(clean_name) < 3:
            clean_name = "Customer"
        clean_name = clean_name[:100]

        # Return URL — Cashfree redirects here after payment completes / fails
        return_url = (
            f"https://jasmine-backend-331312100274.us-central1.run.app"
            f"/cashfree/callback?order_id={{order_id}}"
            f"&firestore_order_id={body.firestoreOrderId or ''}"
        )

        customer = CustomerDetails(
            customer_id=clean_cust_id,
            customer_phone=clean_phone,
            customer_email=(body.email or "customer@example.com").strip(),
            customer_name=clean_name,
        )
        meta = OrderMeta(return_url=return_url)
        req = CreateOrderRequest(
            order_id=merchant_order_id,
            order_amount=round(body.amount, 2),
            order_currency="INR",
            customer_details=customer,
            order_meta=meta,
        )

        resp = _cf_client().PGCreateOrder(req)
        data = resp.data
        return {
            "orderId": data.order_id,
            "paymentSessionId": data.payment_session_id,
        }
    except Exception as e:
        import traceback
        traceback.print_exc()
        raise HTTPException(status_code=400, detail=f"Cashfree order creation failed: {str(e)}")


def deduct_order_stock(order_id: str, order_data: dict = None) -> bool:
    """
    Deducts product stock for an order only once when payment/order succeeds.
    Returns True if stock was deducted, False if already deducted or order not found.
    """
    if not order_data:
        order_data = get_document("orders", order_id)
    if not order_data:
        return False

    # Prevent double deduction
    if order_data.get("stockDeducted"):
        return False

    items = order_data.get("items", [])
    for item in items:
        prod_id = item.get("productId") if isinstance(item, dict) else getattr(item, "productId", None)
        qty = item.get("qty", 1) if isinstance(item, dict) else getattr(item, "qty", 1)
        if prod_id:
            product = get_document("products", prod_id)
            if product is not None:
                current_stock = product.get("stock")
                if current_stock is not None:
                    new_stock = max(0, int(current_stock) - int(qty))
                    update_document("products", prod_id, {"stock": new_stock, "updatedAt": _now()})

    update_document("orders", order_id, {"stockDeducted": True, "updatedAt": _now()})
    return True


@app.get("/cashfree/verify-order")
def cashfree_verify_order(order_id: str, firestore_order_id: str = ""):
    """
    Verifies payment status with Cashfree and updates Firestore order.
    Deducts stock ONLY when payment is confirmed as PAID.
    Returns { status: "PAID" | "ACTIVE" | "EXPIRED", orderId }
    """
    try:
        resp = _cf_client().PGFetchOrder(order_id)
        data = resp.data
        status = data.order_status  # "PAID" | "ACTIVE" | "EXPIRED"

        target_id = firestore_order_id
        if not target_id:
            matching = query_documents("orders", "cashfreeOrderId", "==", order_id)
            if matching:
                target_id = matching[0].get("id")

        if status == "PAID" and target_id:
            update_document("orders", target_id, {
                "status": "confirmed",
                "paymentMethod": "cashfree",
                "cashfreeOrderId": order_id,
                "updatedAt": _now(),
            })
            # Deduct stock only now upon successful payment
            deduct_order_stock(target_id)
        elif status in ("EXPIRED", "FAILED", "TERMINATED", "CANCELLED") and target_id:
            update_document("orders", target_id, {
                "status": "failed",
                "paymentMethod": "cashfree",
                "cashfreeOrderId": order_id,
                "updatedAt": _now(),
            })

        return {"status": status, "orderId": order_id}
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Cashfree verification failed: {str(e)}")


@app.get("/cashfree/callback")
def cashfree_callback(order_id: str, firestore_order_id: str = ""):
    """
    Cashfree redirects to this URL after payment.
    Verifies the order and redirects the user back to the frontend.
    """
    try:
        result = cashfree_verify_order(order_id, firestore_order_id)
        status = result["status"]
    except Exception:
        status = "UNKNOWN"

    paid = status == "PAID"
    # Redirect back to web app — works for Cloud Run and local dev
    frontend_url = os.getenv("FRONTEND_URL", "http://localhost:8081")
    redirect = (
        f"{frontend_url}?cashfree_order={order_id}"
        f"&cashfree_firestore_id={firestore_order_id}"
        f"&status={'success' if paid else 'failed'}"
    )
    return RedirectResponse(redirect)


# ── Razorpay ─────────────────────────────────────────────────────────────────

@app.post("/razorpay/create-order")
def razorpay_create_order(body: dict):
    """
    Creates a Razorpay order.  Falls back to a mock order when
    RAZORPAY_KEY_ID / RAZORPAY_KEY_SECRET are not configured.
    """
    amount_paise = int(body.get("amount", 0) * 100)   # amount in ₹, convert to paise
    currency     = body.get("currency", "INR")

    key_id     = os.getenv("RAZORPAY_KEY_ID", "")
    key_secret = os.getenv("RAZORPAY_KEY_SECRET", "")

    if key_id and key_secret:
        try:
            import razorpay
            client = razorpay.Client(auth=(key_id, key_secret))
            rz_order = client.order.create({"amount": amount_paise, "currency": currency, "payment_capture": 1})
            return rz_order
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"Razorpay error: {e}")

    # ── Mock order (dev / no keys) ──────────────────────────────────────────
    import uuid, time
    return {
        "id":       f"order_mock_{uuid.uuid4().hex[:12]}",
        "amount":   amount_paise,
        "currency": currency,
        "status":   "created",
        "_mock":    True,
    }


# ── PhonePe ──────────────────────────────────────────────────────────────────
import httpx, uuid as _uuid

PHONEPE_CLIENT_ID     = os.getenv("PHONEPE_CLIENT_ID",     "M238Q2WRI65WG_2603310733")
PHONEPE_CLIENT_SECRET = os.getenv("PHONEPE_CLIENT_SECRET", "NmIyNmQxZmYtNTExMy00Zjk1LWEzMDAtNGQ1NTg1NmJlYTU1")
PHONEPE_CLIENT_VERSION = int(os.getenv("PHONEPE_CLIENT_VERSION", "1"))

# UAT (sandbox) base — switch to api.phonepe.com/apis/pg for production
PHONEPE_BASE = os.getenv(
    "PHONEPE_BASE_URL",
    "https://api-preprod.phonepe.com/apis/pg-sandbox"
)

_phonepe_token_cache: dict = {}   # simple in-process cache { token, expires_at }


def _get_phonepe_token() -> str:
    """Return a valid PhonePe OAuth access token, refreshing if expired."""
    import time
    now = time.time()
    cached = _phonepe_token_cache
    if cached.get("token") and cached.get("expires_at", 0) > now + 30:
        return cached["token"]

    resp = httpx.post(
        f"{PHONEPE_BASE}/v1/oauth/token",
        data={
            "client_id":      PHONEPE_CLIENT_ID,
            "client_secret":  PHONEPE_CLIENT_SECRET,
            "client_version": PHONEPE_CLIENT_VERSION,
            "grant_type":     "client_credentials",
        },
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        timeout=15,
    )
    if resp.status_code != 200:
        raise HTTPException(status_code=502, detail=f"PhonePe auth failed: {resp.text}")

    data = resp.json()
    token = data.get("access_token") or data.get("token") or data.get("accessToken")
    expires_in = int(data.get("expires_in", 3600))

    cached["token"] = token
    cached["expires_at"] = now + expires_in
    return token


@app.post("/phonepe/create-order")
def phonepe_create_order(body: dict):
    """
    Initiates a PhonePe payment.
    Request body:
      { amount: float (INR), merchantOrderId: str, redirectUrl: str, userId?: str }
    Returns:
      { redirectUrl: str, merchantOrderId: str, orderId: str }
    """
    amount_paise   = int(float(body.get("amount", 0)) * 100)
    merchant_order_id = body.get("merchantOrderId") or f"ORD-{_uuid.uuid4().hex[:12].upper()}"
    redirect_url   = body.get("redirectUrl", "http://localhost:8081")

    if amount_paise <= 0:
        raise HTTPException(status_code=422, detail="amount must be > 0")

    try:
        token = _get_phonepe_token()
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"PhonePe auth error: {e}")

    payload = {
        "merchantOrderId": merchant_order_id,
        "amount":          amount_paise,
        "expireAfter":     900,           # 15 min window
        "paymentFlow": {
            "type": "PG_CHECKOUT",
            "message": "Jasmine Payment",
            "merchantUrls": {
                "redirectUrl": redirect_url,
            },
        },
    }

    try:
        resp = httpx.post(
            f"{PHONEPE_BASE}/checkout/v2/pay",
            json=payload,
            headers={
                "Content-Type":  "application/json",
                "Authorization": f"O-Bearer {token}",
            },
            timeout=20,
        )
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"PhonePe request failed: {e}")

    if resp.status_code not in (200, 201):
        raise HTTPException(status_code=502, detail=f"PhonePe error: {resp.text}")

    data = resp.json()

    # Extract redirect URL from PhonePe response
    redirect_info = (
        data.get("redirectUrl")
        or data.get("instrumentResponse", {}).get("redirectInfo", {}).get("url")
        or data.get("data", {}).get("instrumentResponse", {}).get("redirectInfo", {}).get("url")
    )

    return {
        "merchantOrderId": merchant_order_id,
        "phonePeOrderId":  data.get("orderId") or data.get("id"),
        "redirectUrl":     redirect_info,
        "raw":             data,
    }


@app.get("/phonepe/order-status/{merchant_order_id}")
def phonepe_order_status(merchant_order_id: str):
    """
    Check payment status for a given merchantOrderId.
    """
    try:
        token = _get_phonepe_token()
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"PhonePe auth error: {e}")

    try:
        resp = httpx.get(
            f"{PHONEPE_BASE}/checkout/v2/order/{merchant_order_id}/status",
            headers={"Authorization": f"O-Bearer {token}"},
            timeout=15,
        )
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"PhonePe request failed: {e}")

    if resp.status_code == 404:
        raise HTTPException(status_code=404, detail="Order not found in PhonePe")
    if resp.status_code != 200:
        raise HTTPException(status_code=502, detail=f"PhonePe status error: {resp.text}")

    return resp.json()


# ── Order creation ────────────────────────────────────────────────────────────
from models import OrderCreate

@app.post("/orders", status_code=201)
def create_order(data: OrderCreate):
    # ── Verify stock availability first ─────────────────────────────────────
    unavailable = []
    for item in data.items:
        p = get_document("products", item.productId)
        if not p:
            unavailable.append(f"{item.name} (Not found)")
            continue
        
        stock = p.get("stock")
        if stock is None:
            continue  # ignore items without stock tracking
            
        if stock < item.qty:
            unavailable.append(f"{item.name} (Only {stock} available)")

    if unavailable:
        raise HTTPException(
            status_code=422, 
            detail=f"Some items are out of stock: {', '.join(unavailable)}"
        )

    # ── Stock is available, proceed ─────────────────────────────────────────
    payload = data.model_dump()
    payload["createdAt"] = _now()
    payload["updatedAt"] = _now()

    order_id = create_document("orders", payload)

    # Optionally save address for the user if they're logged in
    # Only save if this is a genuinely new address (no duplicate by street+city+zip)
    if data.userId and data.address:
        addr = data.address.model_dump()
        street = f"{addr['street']}" + (f", {addr['apartment']}" if addr.get("apartment") else "")
        city    = addr.get("city", "").strip().lower()
        zipCode = addr.get("zipCode", "").strip()

        existing = query_documents("addresses", "userId", "==", data.userId)

        # Check for a duplicate: same street (normalised) + city + zip
        def _is_duplicate(a: dict) -> bool:
            existing_street = a.get("street", "").strip().lower()
            existing_city   = a.get("city",   "").strip().lower()
            existing_zip    = a.get("zipCode","").strip()
            return (
                existing_street == street.strip().lower()
                and existing_city   == city
                and existing_zip    == zipCode
            )

        if not any(_is_duplicate(a) for a in existing):
            is_primary = len(existing) == 0
            create_document("addresses", {
                "userId":    data.userId,
                "label":     "Home",
                "street":    street,
                "city":      addr["city"],
                "state":     addr["state"],
                "zipCode":   addr["zipCode"],
                "country":   addr.get("country", "India"),
                "lat":       addr.get("lat"),
                "lng":       addr.get("lng"),
                "mapUrl":    addr.get("mapUrl"),
                "isPrimary": is_primary,
                "createdAt": _now(),
            })

    # ── Deduct stock ONLY IF order is already confirmed (e.g. COD) ────────
    if payload.get("status") == "confirmed":
        deduct_order_stock(order_id, payload)
        payload["stockDeducted"] = True
    else:
        # Pending payment: stock is NOT deducted until payment succeeds
        payload["stockDeducted"] = False
        update_document("orders", order_id, {"stockDeducted": False})

    return {"id": order_id, **payload}


# ── Subscriptions ─────────────────────────────────────────────────────────────

@app.get("/subscriptions/products")
def list_subscribable_products():
    """All products that have subscriptionAvailable == True."""
    products = get_all_documents("products")
    return [p for p in products if p.get("subscriptionAvailable", False)]


@app.get("/users/{user_id}/subscriptions")
def get_user_subscriptions(user_id: str):
    """Return all subscriptions for a user, newest first."""
    subs = query_documents("subscriptions", "userId", "==", user_id)
    subs.sort(key=lambda s: s.get("createdAt", ""), reverse=True)
    return subs


@app.post("/subscriptions", status_code=201)
def create_subscription(data: dict):
    """
    Create a new subscription.
    Expected fields: userId, productId, productName, productImage,
      productPrice, productUnit, frequency (daily|weekly|biweekly|monthly),
      quantity, deliveryAddress (dict).
    """
    required = ["userId", "productId", "frequency", "quantity"]
    for field in required:
        if field not in data:
            raise HTTPException(status_code=422, detail=f"Missing required field: {field}")

    payload = {
        **data,
        "status": "active",       # active | paused | cancelled
        "createdAt": _now(),
        "updatedAt": _now(),
        "nextDelivery": None,
    }
    sub_id = create_document("subscriptions", payload)
    return {"id": sub_id, **payload}


@app.put("/subscriptions/{sub_id}/pause")
def pause_subscription(sub_id: str):
    sub = get_document("subscriptions", sub_id)
    if not sub:
        raise HTTPException(status_code=404, detail="Subscription not found")
    update_document("subscriptions", sub_id, {"status": "paused", "updatedAt": _now()})
    return {"id": sub_id, "status": "paused"}


@app.put("/subscriptions/{sub_id}/resume")
def resume_subscription(sub_id: str):
    sub = get_document("subscriptions", sub_id)
    if not sub:
        raise HTTPException(status_code=404, detail="Subscription not found")
    update_document("subscriptions", sub_id, {"status": "active", "updatedAt": _now()})
    return {"id": sub_id, "status": "active"}


@app.delete("/subscriptions/{sub_id}")
def cancel_subscription(sub_id: str):
    sub = get_document("subscriptions", sub_id)
    if not sub:
        raise HTTPException(status_code=404, detail="Subscription not found")
    update_document("subscriptions", sub_id, {"status": "cancelled", "updatedAt": _now()})
    return {"message": "Subscription cancelled", "id": sub_id}


# ── Wallet ─────────────────────────────────────────────────────────────────────

@app.get("/users/{user_id}/wallet")
def get_wallet(user_id: str):
    """Return the current wallet balance for a user."""
    user = get_document("users", user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    return {"userId": user_id, "balance": user.get("walletBalance", 0.0)}


@app.post("/users/{user_id}/wallet/topup")
def topup_wallet(user_id: str, body: dict):
    """
    Add funds to the user's wallet.
    Minimum top-up is ₹100.
    body: { amount: float }
    """
    user = get_document("users", user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    amount = float(body.get("amount", 0))
    if amount < 100:
        raise HTTPException(status_code=422, detail="Minimum top-up amount is ₹100")

    current = float(user.get("walletBalance", 0.0))
    new_balance = round(current + amount, 2)

    update_document("users", user_id, {"walletBalance": new_balance, "updatedAt": _now()})

    # Log the transaction
    create_document("walletTransactions", {
        "userId": user_id,
        "type": "credit",
        "amount": amount,
        "balance": new_balance,
        "note": "Top-up",
        "createdAt": _now(),
    })

    return {"userId": user_id, "balance": new_balance, "credited": amount}


@app.post("/users/{user_id}/wallet/deduct")
def deduct_wallet(user_id: str, body: dict):
    """
    Deduct funds from the user's wallet.
    body: { amount: float, note: str }
    """
    user = get_document("users", user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    amount = float(body.get("amount", 0))
    current = float(user.get("walletBalance", 0.0))

    if current < amount:
        raise HTTPException(status_code=422, detail="Insufficient wallet balance")

    new_balance = round(current - amount, 2)
    update_document("users", user_id, {"walletBalance": new_balance, "updatedAt": _now()})

    create_document("walletTransactions", {
        "userId": user_id,
        "type": "debit",
        "amount": amount,
        "balance": new_balance,
        "note": body.get("note", "Deduction"),
        "createdAt": _now(),
    })

    return {"userId": user_id, "balance": new_balance, "debited": amount}


@app.get("/users/{user_id}/wallet/transactions")
def get_wallet_transactions(user_id: str):
    """Return all wallet transactions for a user, newest first."""
    txns = query_documents("walletTransactions", "userId", "==", user_id)
    txns.sort(key=lambda t: t.get("createdAt", ""), reverse=True)
    return txns


# ── Subscription delivery processor ────────────────────────────────────────────

from datetime import date, timedelta

DAY_MAP = {"sun": 0, "mon": 1, "tue": 2, "wed": 3, "thu": 4, "fri": 5, "sat": 6}


def _compute_next_delivery(sub: dict, after_date: date) -> date:
    """Return the next delivery date on or after `after_date` for a subscription."""
    freq = sub.get("frequency", "weekly")
    start = date.fromisoformat(sub["startDate"]) if sub.get("startDate") else after_date

    if freq == "daily":
        return after_date

    if freq == "weekly":
        # Next weekly slot from start date
        delta = (after_date - start).days
        weeks = max(0, -(-delta // 7))   # ceil div
        return start + timedelta(weeks=weeks)

    if freq == "every_n_days":
        n = int(sub.get("nDays") or 2)
        delta = (after_date - start).days
        cycles = max(0, -(-delta // n))
        return start + timedelta(days=cycles * n)

    if freq == "custom":
        custom_days = sub.get("customDays") or []
        day_nums = sorted(set(DAY_MAP[d] for d in custom_days if d in DAY_MAP))
        if not day_nums:
            return after_date
        dow = after_date.weekday()  # Mon=0 … Sun=6
        # find next matching day of week on or after after_date
        for d in day_nums:
            # Python weekday: Mon=0, but DAY_MAP: sun=0, mon=1 …
            # Convert DAY_MAP to Python weekday: (d - 1) % 7
            py_dow = (d - 1) % 7
            diff = (py_dow - dow) % 7
            return after_date + timedelta(days=diff)
        return after_date

    return after_date


def _is_due_today(sub: dict, today: date) -> bool:
    """Return True if a subscription has a delivery due today."""
    start_str = sub.get("startDate")
    if not start_str:
        return False
    start = date.fromisoformat(start_str)
    if start > today:
        return False  # hasn't started yet

    # Use stored nextDelivery if available; otherwise compute from start
    next_str = sub.get("nextDelivery")
    if next_str:
        try:
            return date.fromisoformat(next_str) <= today
        except ValueError:
            pass
    return _compute_next_delivery(sub, today) == today


@app.post("/subscriptions/process-due")
def process_due_subscriptions():
    """
    Process all active subscriptions whose delivery is due today.
    For each:
      - Check wallet balance >= order amount
      - Check product stock > 0 (if stock field exists)
      - If OK: create order, deduct wallet, update nextDelivery
      - If not: create a failed order with failureReason, update nextDelivery anyway
    Returns a summary dict.
    """
    today = date.today()
    today_str = today.isoformat()

    all_subs = get_all_documents("subscriptions")
    active = [s for s in all_subs if s.get("status") == "active"]

    placed = []
    failed = []
    skipped = 0

    for sub in active:
        if not _is_due_today(sub, today):
            skipped += 1
            continue

        sub_id    = sub["id"]
        user_id   = sub.get("userId")
        qty       = int(sub.get("quantity", 1))
        price     = float(sub.get("productPrice") or 0)
        order_amt = round(price * qty, 2)

        # ── Compute next delivery AFTER today ──────────────────────────────
        next_d = _compute_next_delivery(sub, today + timedelta(days=1))
        next_str = next_d.isoformat()

        failure_reason = None

        # ── Wallet check ──────────────────────────────────────────────────
        user = get_document("users", user_id) if user_id else None
        wallet = float(user.get("walletBalance", 0)) if user else 0
        if wallet < order_amt:
            failure_reason = f"Insufficient wallet balance (₹{wallet:.2f} < ₹{order_amt:.2f})"

        # ── Stock check ───────────────────────────────────────────────────
        if not failure_reason:
            product = get_document("products", sub.get("productId", ""))
            if product:
                stock = product.get("stock")
                if stock is not None and int(stock) < qty:
                    failure_reason = f"Insufficient stock ({stock} available, {qty} requested)"

        # ── Build base order payload ───────────────────────────────────────
        order_payload = {
            "userId":          user_id,
            "subscriptionId":  sub_id,
            "source":          "subscription",
            "items": [{
                "productId":   sub.get("productId"),
                "productName": sub.get("productName"),
                "productImage":sub.get("productImage"),
                "price":       price,
                "quantity":    qty,
            }],
            "totalAmount":     order_amt,
            "deliveryAddress": sub.get("deliveryAddress"),
            "frequency":       sub.get("frequency"),
            "status":          "placed" if not failure_reason else "failed",
            "failureReason":   failure_reason,
            "deliveryDate":    today_str,
            "createdAt":       _now(),
            "updatedAt":       _now(),
        }

        if failure_reason:
            order_id = create_document("orders", order_payload)
            failed.append({"subscriptionId": sub_id, "orderId": order_id, "reason": failure_reason})
        else:
            # Create successful order
            order_id = create_document("orders", order_payload)

            # Deduct wallet
            new_balance = round(wallet - order_amt, 2)
            update_document("users", user_id, {"walletBalance": new_balance, "updatedAt": _now()})
            create_document("walletTransactions", {
                "userId":    user_id,
                "type":      "debit",
                "amount":    order_amt,
                "balance":   new_balance,
                "note":      f"Subscription order – {sub.get('productName', '')}",
                "orderId":   order_id,
                "createdAt": _now(),
            })

            placed.append({"subscriptionId": sub_id, "orderId": order_id, "amount": order_amt})

            # ── Deduct stock ────────────────────────────────────────────
            if product:
                current_stock = product.get("stock")
                if current_stock is not None:
                    new_stock = max(0, int(current_stock) - qty)
                    update_document("products", sub.get("productId", ""), {"stock": new_stock, "updatedAt": _now()})

        # ── Always advance the next delivery date ──────────────────────────
        update_document("subscriptions", sub_id, {
            "nextDelivery": next_str,
            "updatedAt":    _now(),
        })

    return {
        "processedDate": today_str,
        "totalActive":   len(active),
        "skipped":       skipped,
        "placed":        len(placed),
        "failed":        len(failed),
        "placedOrders":  placed,
        "failedOrders":  failed,
    }


# ── Notifications & Devices ───────────────────────────────────────────────────

from models import PushTokenCreate, NotificationCreate

@app.post("/users/{user_id}/push-token")
def save_push_token(user_id: str, data: PushTokenCreate):
    if not get_document("users", user_id):
        raise HTTPException(status_code=404, detail="User not found")
    
    # Check if token already exists for this user
    tokens = query_documents("push_tokens", "userId", "==", user_id)
    for t in tokens:
        if t.get("token") == data.token:
            update_document("push_tokens", t["id"], {"updatedAt": _now()})
            return {"message": "Token already saved"}
            
    create_document("push_tokens", {
        "userId": user_id,
        "token": data.token,
        "deviceType": data.deviceType,
        "createdAt": _now(),
        "updatedAt": _now(),
    })
    return {"message": "Token saved"}

@app.get("/notifications/user/{user_id}")
def get_user_notifications(user_id: str):
    """Get notifications for a specific user, plus all topic-based notifications (e.g., 'all')"""
    if not get_document("users", user_id):
        raise HTTPException(status_code=404, detail="User not found")
        
    user_nots = query_documents("notifications", "userId", "==", user_id)
    topic_nots = query_documents("notifications", "topic", "==", "all")
    
    combined = user_nots + topic_nots
    # Sort newest first
    combined.sort(key=lambda x: x.get("createdAt", ""), reverse=True)
    return combined

@app.put("/notifications/{notif_id}/read")
def mark_notification_read(notif_id: str):
    notif = get_document("notifications", notif_id)
    if not notif:
        raise HTTPException(status_code=404, detail="Notification not found")
    update_document("notifications", notif_id, {"read": True, "updatedAt": _now()})
    return {"message": "Notification marked as read"}

@app.post("/notifications/send")
def send_notification(data: NotificationCreate):
    """
    Send a notification to a specific user or topic.
    Admin only (ideally protected, but keeping simple for now)
    """
    from firebase_admin import messaging
    
    payload = data.model_dump()
    payload["read"] = False
    payload["createdAt"] = _now()
    payload["updatedAt"] = _now()
    
    notif_id = create_document("notifications", payload)
    
    try:
        data_str = {str(k): str(v) for k, v in (data.data or {}).items()}
        
        if data.userId:
            tokens = query_documents("push_tokens", "userId", "==", data.userId)
            token_strs = [t.get("token") for t in tokens if t.get("token")]
            if token_strs:
                message = messaging.MulticastMessage(
                    notification=messaging.Notification(
                        title=data.title,
                        body=data.body,
                    ),
                    data=data_str,
                    tokens=token_strs,
                )
                try:
                    messaging.send_each_for_multicast(message)
                except AttributeError:
                    messaging.send_multicast(message)
        else:
            topic = data.topic or "all"
            message = messaging.Message(
                notification=messaging.Notification(
                    title=data.title,
                    body=data.body,
                ),
                data=data_str,
                topic=topic,
            )
            messaging.send(message)
            
    except Exception as e:
        print(f"Error sending FCM notification: {e}")
        # Do not fail because DB logic succeeded
        
    return {"id": notif_id, "message": "Notification queued", **payload}
