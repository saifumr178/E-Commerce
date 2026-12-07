from flask import Flask, render_template, redirect, url_for, request, session, flash
from flask_login import LoginManager, login_user, logout_user, login_required, current_user
from werkzeug.security import generate_password_hash, check_password_hash
from models import db, User, Product, Order

app = Flask(__name__)
app.config['SECRET_KEY'] = 'change-this-secret-key-in-production'
app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///store.db'
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False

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
    cart = session.get('cart', {})
    if not cart:
        flash('Your cart is empty.', 'warning')
        return redirect(url_for('index'))
        
    total = 0.0
    for str_id, qty in cart.items():
        product = Product.query.get(int(str_id))
        if product and product.stock >= qty:
            product.stock -= qty
            total += product.price * qty
        else:
            flash(f'Insufficient stock for {product.name}.', 'danger')
            return redirect(url_for('view_cart'))
            
    new_order = Order(user_id=current_user.id, total_amount=total)
    db.session.add(new_order)
    db.session.commit()
    
    session['cart'] = {}
    flash(f'Order #{new_order.id} placed successfully! Total: ${total:.2f}', 'success')
    return redirect(url_for('index'))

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