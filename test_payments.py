import unittest
from types import SimpleNamespace
from unittest.mock import patch

import app as store_app
from models import db, User, Product, Order, Payment
from werkzeug.security import generate_password_hash


class PaymentFlowTests(unittest.TestCase):
    def setUp(self):
        store_app.app.config.update(
            TESTING=True,
            SECRET_KEY='test-secret',
            SQLALCHEMY_DATABASE_URI='sqlite:///:memory:',
            STRIPE_SECRET_KEY='sk_test_example',
            STRIPE_WEBHOOK_SECRET='whsec_test_example',
        )
        with store_app.app.app_context():
            db.session.remove()
            db.drop_all()
            db.create_all()
            user = User(
                username='buyer',
                password_hash=generate_password_hash('test-password'),
            )
            product = Product(
                name='Test product',
                description='A product for testing',
                price=12.34,
                stock=3,
            )
            db.session.add_all([user, product])
            db.session.commit()
            self.user_id = user.id
            self.product_id = product.id

        self.client = store_app.app.test_client()
        self.client.post(
            '/login',
            data={'username': 'buyer', 'password': 'test-password'},
        )
        with self.client.session_transaction() as cart_session:
            cart_session['cart'] = {str(self.product_id): 2}

    def tearDown(self):
        with store_app.app.app_context():
            db.session.remove()
            db.drop_all()
            db.engine.dispose()

    @patch('app.stripe.checkout.Session.create')
    def test_paid_checkout_creates_order_once_and_reduces_stock(self, create_session):
        create_session.return_value = SimpleNamespace(
            id='cs_test_123',
            url='https://checkout.stripe.test/session',
        )
        response = self.client.post('/checkout')

        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.location, 'https://checkout.stripe.test/session')
        line_item = create_session.call_args.kwargs['line_items'][0]
        self.assertEqual(line_item['price_data']['currency'], 'inr')
        self.assertEqual(line_item['price_data']['unit_amount'], 1234)

        with store_app.app.app_context():
            payment = Payment.query.one()
            paid_session = {
                'id': payment.stripe_session_id,
                'metadata': {
                    'payment_id': payment.id,
                    'user_id': str(self.user_id),
                },
                'payment_status': 'paid',
                'currency': 'inr',
                'amount_total': 2468,
            }

        event = {
            'type': 'checkout.session.completed',
            'data': {'object': paid_session},
        }
        with patch('app.stripe.Webhook.construct_event', return_value=event):
            first_response = self.client.post(
                '/stripe/webhook',
                data=b'{}',
                headers={'Stripe-Signature': 'test-signature'},
            )
            duplicate_response = self.client.post(
                '/stripe/webhook',
                data=b'{}',
                headers={'Stripe-Signature': 'test-signature'},
            )

        self.assertEqual(first_response.status_code, 200)
        self.assertEqual(duplicate_response.status_code, 200)
        with store_app.app.app_context():
            self.assertEqual(Order.query.count(), 1)
            self.assertEqual(db.session.get(Product, self.product_id).stock, 1)
            self.assertEqual(db.session.get(Payment, payment.id).status, 'paid')

    def test_checkout_explains_missing_stripe_configuration(self):
        store_app.app.config['STRIPE_SECRET_KEY'] = None

        response = self.client.post('/checkout', follow_redirects=True)

        self.assertEqual(response.status_code, 200)
        self.assertIn(b'STRIPE_SECRET_KEY', response.data)
        with store_app.app.app_context():
            self.assertEqual(Payment.query.count(), 0)


if __name__ == '__main__':
    unittest.main()
 