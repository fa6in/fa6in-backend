# assessment/alert_urls.py — alertes enseignant, montées sous /api/alerts/

from django.urls import path
from .views import TeacherAlertViewSet

urlpatterns = [
    path('', TeacherAlertViewSet.as_view({'get': 'list'}), name='alert-list'),
    path('<int:pk>/', TeacherAlertViewSet.as_view({'get': 'retrieve', 'patch': 'partial_update'}), name='alert-detail'),
]
