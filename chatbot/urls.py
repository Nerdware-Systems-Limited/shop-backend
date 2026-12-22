from django.urls import path

from . import views

urlpatterns = [
    path('conversations/', views.ConversationView.as_view()),
    path('conversations/<int:pk>/messages/', views.MessageView.as_view()),
    path('conversations/<int:pk>/cart/', views.CartSyncView.as_view()),
    path('conversations/<int:pk>/feedback/', views.FeedbackView.as_view()),
    path('conversations/<int:pk>/actions/<uuid:action_id>/<str:verb>/', views.ActionView.as_view()),
    path('tickets/', views.TicketListView.as_view()),
    path('tickets/<int:pk>/', views.TicketThreadView.as_view()),
    path('tickets/<int:pk>/resolve/', views.TicketResolveView.as_view()),
]
