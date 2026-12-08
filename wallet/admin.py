from django.contrib import admin, messages

from .adjustments import record_adjustment
from .models import Transaction, Wallet


@admin.register(Wallet)
class WalletAdmin(admin.ModelAdmin):
    list_display = ("user", "available", "held", "updated_at")
    list_editable = ("available",)
    search_fields = ("user__username",)
    readonly_fields = ("user", "updated_at")

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def save_model(self, request, obj, form, change):
        """You can still type new balances here. The change is also written in the ledger,
        so the audit page can explain where the money came from."""
        if not change:
            return super().save_model(request, obj, form, change)

        if obj.available < 0 or obj.held < 0:
            messages.error(request, f"{obj.user}: a balance cannot be negative. Nothing was changed.")
            return

        old = Wallet.objects.get(pk=obj.pk)
        record_adjustment(
            obj.user_id,
            available=obj.available - old.available,
            held=obj.held - old.held,
            by=request.user.username,
        )


@admin.register(Transaction)
class TransactionAdmin(admin.ModelAdmin):
    list_display = ("created_at", "wallet", "kind", "status", "amount", "provider_ref", "reference")
    list_filter = ("kind", "status")
    search_fields = ("reference", "provider_ref", "wallet__user__username")

    # The ledger is a permanent record: nobody edits or deletes it.
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False