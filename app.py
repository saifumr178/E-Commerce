import json
import os
from decimal import Decimal

import stripe
from dotenv import load_dotenv
from flask import Flask, render_template, redirect, url_for, request, session, flash
from flask_login import LoginManager, login_user, logout_user, login_required, current_user
from werkzeug.security import generate_password_hash, check_password_hash
from models import db, User, Product, Order, Payment

load_dotenv()

app = Flask(__name__)
app.config['SECRET_KEY'] = os.environ.get('FLASK_SECRET_KEY', 'change-this-secret-key-in-production')
app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///store.db'
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
app.config['STRIPE_SECRET_KEY'] = os.environ.get('STRIPE_SECRET_KEY')
app.config['STRIPE_WEBHOOK_SECRET'] = os.environ.get('STRIPE_WEBHOOK_SECRET')

db.init_app(app)

login_manager = LoginManager()
login_manager.login_view = 'login'
login_manager.init_app(app)

@login_manager.user_loader
def load_user(user_id):
    return User.query.get(int(user_id))

# --- ROUTES ---

@app.route('/')
def index():
    products = Product.query.all()
    return render_template('index.html', products=products)

@app.route('/add_to_cart/<int:product_id>', methods=['POST'])
def add_to_cart(product_id):
    product = Product.query.get_or_404(product_id)
    cart = session.get('cart', {})
    str_id = str(product_id)
    
    if str_id in cart:
        if cart[str_id] < product.stock:
            cart[str_id] += 1
        else:
            flash('Maximum available stock reached.', 'warning')
    else:
        cart[str_id] = 1
        
    session['cart'] = cart
    flash(f'Added {product.name} to cart.', 'success')
    return redirect(url_for('index'))

@app.route('/cart')
def view_cart():
    cart = session.get('cart', {})
    cart_items = []
    total = 0.0
    
    for str_id, qty in cart.items():
        product = Product.query.get(int(str_id))
        if product:
            subtotal = product.price * qty
            total += subtotal
            cart_items.append({
                'product': product,
                'quantity': qty,
                'subtotal': subtotal
            })
            
    return render_template('cart.html', cart_items=cart_items, total=total)

@app.route('/remove_from_cart/<int:product_id>')
def remove_from_cart(product_id):
    cart = session.get('cart', {})
    str_id = str(product_id)
    if str_id in cart:
        del cart[str_id]
        session['cart'] = cart
    return redirect(url_for('view_cart'))

@app.route('/checkout', methods=['POST'])
@login_required
def checkout():
    stripe.api_key = app.config['STRIPE_SECRET_KEY']
    if not stripe.api_key:
        flash(
            'Stripe is not configured. Add your Stripe test secret key to .env as '
            'STRIPE_SECRET_KEY, then restart the app.',
            'danger',
        )
        return redirect(url_for('view_cart'))

    cart = session.get('cart', {})
    if not cart:
        flash('Your cart is empty.', 'warning')
        return redirect(url_for('index'))

    products = []
    try:
        for str_id, quantity in cart.items():
            product_id = int(str_id)
            if not isinstance(quantity, int) or isinstance(quantity, bool) or quantity < 1:
                raise ValueError('Invalid cart quantity')
            product = db.session.get(Product, product_id)
            if not product or product.stock < quantity:
                flash('A product in your cart is unavailable or has insufficient stock.', 'danger')
                return redirect(url_for('view_cart'))
            products.append((product, quantity))
    except (AttributeError, TypeError, ValueError):
        flash('Your cart contains invalid items. Please review it and try again.', 'danger')
        return redirect(url_for('view_cart'))

    total_paise = sum(
        int((Decimal(str(product.price)) * 100).quantize(Decimal('1'))) * quantity
        for product, quantity in products
    )
    payment = Payment(
        user_id=current_user.id,
        cart_json=json.dumps({str(product.id): quantity for product, quantity in products}),
        amount_paise=total_paise,
    )
    db.session.add(payment)
    db.session.commit()

    line_items = [
        {
            'price_data': {
                'currency': 'inr',
                'product_data': {
                    'name': product.name,
                    'description': product.description[:500] or product.name,
                },
                'unit_amount': int(
                    (Decimal(str(product.price)) * 100).quantize(Decimal('1'))
                ),
            },
            'quantity': quantity,
        }
        for product, quantity in products
    ]

    try:
        checkout_session = stripe.checkout.Session.create(
            mode='payment',
            line_items=line_items,
            success_url=url_for('payment_success', _external=True) + '?session_id={CHECKOUT_SESSION_ID}',
            cancel_url=url_for('payment_cancel', _external=True),
            metadata={
                'payment_id': payment.id,
                'user_id': str(current_user.id),
            },
        )
    except stripe.StripeError:
        payment.status = 'failed'
        db.session.commit()
        app.logger.exception('Stripe Checkout session creation failed')
        flash('Could not start the payment. Please try again.', 'danger')
        return redirect(url_for('view_cart'))

    payment.stripe_session_id = checkout_session.id
    db.session.commit()
    return redirect(checkout_session.url, code=303)


def fulfill_paid_checkout(checkout_session):
    metadata = checkout_session.get('metadata') or {}
    payment = db.session.get(Payment, metadata.get('payment_id'))
    if (
        not payment
        or metadata.get('user_id') != str(payment.user_id)
        or checkout_session.get('payment_status') != 'paid'
        or checkout_session.get('currency') != 'inr'
        or checkout_session.get('amount_total') != payment.amount_paise
        or (
            payment.stripe_session_id
            and payment.stripe_session_id != checkout_session.get('id')
        )
    ):
        app.logger.error('Stripe Checkout session did not match a pending payment')
        return False

    if payment.status == 'paid':
        return True
    if payment.status != 'pending':
        return False

    cart = json.loads(payment.cart_json)
    products = []
    for product_id, quantity in cart.items():
        product = db.session.get(Product, int(product_id))
        if not product or product.stock < quantity:
            payment.status = 'stock_issue'
            db.session.commit()
            app.logger.error(
                'Paid Stripe checkout %s could not be fulfilled because stock changed',
                checkout_session.get('id'),
            )
            return False
        products.append((product, quantity))

    for product, quantity in products:
        product.stock -= quantity

    order = Order(user_id=payment.user_id, total_amount=payment.amount_paise / 100)
    db.session.add(order)
    db.session.flush()
    payment.order_id = order.id
    payment.stripe_session_id = checkout_session.get('id')
    payment.status = 'paid'
    db.session.commit()
    return True


@app.route('/payment/success')
@login_required
def payment_success():
    stripe.api_key = app.config['STRIPE_SECRET_KEY']
    session_id = request.args.get('session_id')
    if not stripe.api_key or not session_id:
        flash(
            'We could not verify your payment. Check Stripe configuration and try again.',
            'danger',
        )
        return redirect(url_for('view_cart'))

    try:
        checkout_session = stripe.checkout.Session.retrieve(session_id)
    except stripe.StripeError:
        app.logger.exception('Could not verify Stripe Checkout session')
        flash('We could not verify your payment. Please try again.', 'danger')
        return redirect(url_for('view_cart'))

    metadata = checkout_session.get('metadata') or {}
    if metadata.get('user_id') != str(current_user.id) or not fulfill_paid_checkout(checkout_session):
        flash('Payment is still being verified or needs assistance. Please contact the store owner.', 'warning')
        return redirect(url_for('view_cart'))

    payment = db.session.get(Payment, metadata.get('payment_id'))
    current_cart = session.get('cart', {})
    if payment and current_cart == json.loads(payment.cart_json):
        session['cart'] = {}
    flash('Payment received and order placed successfully.', 'success')
    return redirect(url_for('index'))


@app.route('/payment/cancel')
@login_required
def payment_cancel():
    flash('Payment was cancelled. Your cart is still available.', 'warning')
    return redirect(url_for('view_cart'))


@app.route('/stripe/webhook', methods=['POST'])
def stripe_webhook():
    webhook_secret = app.config['STRIPE_WEBHOOK_SECRET']
    if not webhook_secret:
        app.logger.error('Stripe webhook secret is not configured')
        return 'Webhook is not configured', 503

    try:
        event = stripe.Webhook.construct_event(
            request.get_data(),
            request.headers.get('Stripe-Signature', ''),
            webhook_secret,
        )
    except (ValueError, stripe.SignatureVerificationError):
        return 'Invalid webhook signature or payload', 400

    if event['type'] == 'checkout.session.completed':
        fulfill_paid_checkout(event['data']['object'])

    return '', 200

# --- AUTHENTICATION ---

@app.route('/register', methods=['GET', 'POST'])
def register():
    if request.method == 'POST':
        username = request.form['username']
        password = request.form['password']
        
        if User.query.filter_by(username=username).first():
            flash('Username already exists.', 'danger')
            return redirect(url_for('register'))
            
        hashed_pw = generate_password_hash(password)
        new_user = User(username=username, password_hash=hashed_pw)
        db.session.add(new_user)
        db.session.commit()
        
        flash('Account created! Please log in.', 'success')
        return redirect(url_for('login'))
    return render_template('register.html')

@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        username = request.form['username']
        password = request.form['password']
        user = User.query.filter_by(username=username).first()
        
        if user and check_password_hash(user.password_hash, password):
            login_user(user)
            return redirect(url_for('index'))
        flash('Invalid username or password.', 'danger')
    return render_template('login.html')

@app.route('/logout')
@login_required
def logout():
    logout_user()
    return redirect(url_for('index'))

# --- DATABASE SEEDING ---

def seed_database():
    with app.app_context():
        db.create_all()
        if Product.query.count() == 0:
            sample_products = [
                Product(name="Wireless Mechanical Keyboard", description="Tactile switches with RGB backlight.", price=89.99, stock=15, image_url="https://picsum.photos/seed/kb/300/200"),
                Product(name="Noise-Cancelling Headphones", description="Over-ear wireless headphones with 30h battery.", price=199.50, stock=8, image_url="https://picsum.photos/seed/hp/300/200"),
                Product(name="USB-C Multiport Hub", description="7-in-1 adapter with 4K HDMI and PD charging.", price=34.99, stock=25, image_url="https://picsum.photos/seed/hub/300/200"),
                Product(name="Ergonomic Vertical Mouse", description="Designed to reduce wrist strain during long workdays.", price=45.00, stock=12, image_url="https://picsum.photos/seed/mouse/300/200"),
            ]
            db.session.bulk_save_objects(sample_products)
            db.session.commit()

if __name__ == '__main__':
    seed_database()
    app.run(debug=True)