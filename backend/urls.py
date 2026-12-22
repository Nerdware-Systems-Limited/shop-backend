"""
URL configuration for backend project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/4.2/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.contrib import admin
from django.urls import path, include
from rest_framework.routers import DefaultRouter
from rest_framework_simplejwt.views import TokenObtainPairView, TokenRefreshView
from drf_yasg.views import get_schema_view
from drf_yasg import openapi
from rest_framework import permissions
from products.views import CategoryViewSet, BrandViewSet, ProductViewSet, ReviewViewSet
from dashboard.urls import urlpatterns as dashboard_urls
from django.views.generic import TemplateView
from products.feeds import google_product_feed
from rest_framework.throttling import ScopedRateThrottle


class ThrottledTokenObtainPairView(TokenObtainPairView):
    """JWT login with a strict per-IP rate limit (brute-force protection)."""
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'auth'


schema_view = get_schema_view(
    openapi.Info(
        title="SoundWaveAudio API",
        default_version='v1',
        description="Complete API for SoundWaveAudio speaker company",
        contact=openapi.Contact(email="api@soundsltd.com"),
        license=openapi.License(name="MIT License"),
    ),
    public=True,
    permission_classes=[permissions.AllowAny],
)

router = DefaultRouter()
router.register(r'categories', CategoryViewSet)
router.register(r'brands', BrandViewSet)
router.register(r'products', ProductViewSet)
router.register(r'reviews', ReviewViewSet)

urlpatterns = [
    path('admin/', admin.site.urls),
    path('google-feed.xml', google_product_feed, name='google-product-feed'),
    path('admin/dashboard/', include(dashboard_urls)),
    path('api/', include(router.urls)),
    path('api/customers/', include('customers.urls')),
    path('api/orders/', include('orders.urls')),
    path('api/inventory/', include('inventory.urls')),
    path('api/payments/', include('payments.urls')),
    path('api/installations/', include('installations.urls')),
    path('api/chatbot/', include('chatbot.urls')),
    path('api/auth/token/', ThrottledTokenObtainPairView.as_view(), name='token_obtain_pair'),
    path('api/auth/token/refresh/', TokenRefreshView.as_view(), name='token_refresh'),
    path('swagger/', schema_view.with_ui('swagger', cache_timeout=0), name='schema-swagger-ui'),
    path('redoc/', schema_view.with_ui('redoc', cache_timeout=0), name='schema-redoc'),
    # Notifications App
    path('notifications/', include('notifications.urls')),
    path('firebase-messaging-sw.js',
         TemplateView.as_view(
             template_name='firebase-messaging-sw.js',
             content_type='application/javascript'
         ),
         name='firebase-sw'),
]