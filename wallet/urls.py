from django.urls import path

from . import views

app_name = "wallet"

urlpatterns = [
    path("", views.wallet_page, name="wallet"),
    path("audit/", views.audit_page, name="audit"),
]