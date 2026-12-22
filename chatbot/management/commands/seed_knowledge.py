from django.core.management.base import BaseCommand

from chatbot.models import KnowledgeDocument

# Mirrors frontend/src/pages/{ShippingPolicy,ReturnsExchanges}.jsx. Edit in Django admin afterwards;
# re-running only creates missing slugs unless --overwrite is given.
DOCS = [
    ('contact-support', 'Contact details and how to reach support', '/contact',
     'Email: info@soundwaveaudio.co.ke. Phone: +254 724 013 583. Website: soundwaveaudio.co.ke. '
     'Messages sent through the website contact form get a reply within 1-2 business days. '
     'These are the only official contact details; do not give any other email address or phone number.'),
    ('shipping-zones', 'Delivery zones, costs and times', '/shipping-policy',
     'Nairobi CBD: 1-2 business days, KES 500, free for orders over KES 5,000. '
     'Nairobi Metropolitan: 2-3 business days, KES 800, free over KES 8,000. '
     'Kiambu, Thika, Machakos: 3-4 business days, KES 1,200, free over KES 10,000. '
     'Other major towns: 5-7 business days, KES 2,500, quoted per location. '
     'Custom installations take 3-5 days. Equipment needing professional setup may take extra processing time.'),
    ('returns-windows', 'Returns and exchanges: timeframes by reason', '/returns',
     'Return windows by reason: defective or damaged product 7 days (full refund or replacement); '
     'wrong item received 3 days (exchange or refund); not as described 7 days (refund or exchange); '
     'changed mind 14 days (store credit, 15% restocking fee applies); installation issue 30 days '
     '(repair or technical support). Overall the system accepts return requests up to 30 days after delivery; '
     'staff apply the reason-specific window when reviewing.'),
    ('returns-process', 'How a return works', '/returns',
     'Steps: 1 contact support within the timeframe, 2 receive an RMA number, 3 package the product with all '
     'original packaging and accessories, 4 bring it to our Ngara showroom for inspection, 5 receive a refund, '
     'exchange or repair within 7-10 business days after inspection. Exchanges are processed in 3-5 business days. '
     'Not returnable: custom-installed audio systems, products without original packaging, items damaged by improper '
     'installation, modified products, digital products and software.'),
    ('warranty', 'Warranty', '/returns',
     'Most products carry 1-2 years manufacturer warranty (see each product page). For warranty claims the '
     'equipment must have been professionally installed at our workshop or by certified installers.'),
    ('payments', 'Payment methods', '',
     'Pay with M-Pesa (STK push prompt on your phone at checkout), PayPal, or cash on delivery where offered. '
     'We never take card numbers or PINs in chat.'),
]


class Command(BaseCommand):
    help = 'Seed chatbot knowledge documents from the storefront policy pages.'

    def add_arguments(self, parser):
        parser.add_argument('--overwrite', action='store_true')

    def handle(self, *args, **opts):
        for slug, title, url, body in DOCS:
            if opts['overwrite']:
                KnowledgeDocument.objects.update_or_create(slug=slug, defaults=dict(title=title, url=url, body=body))
            else:
                KnowledgeDocument.objects.get_or_create(slug=slug, defaults=dict(title=title, url=url, body=body))
        self.stdout.write(self.style.SUCCESS(f'{len(DOCS)} knowledge documents ready'))
