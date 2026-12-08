from functools import wraps

from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import render

from .audit import PERIODS, build_report
from .models import Wallet


def superuser_only(view):
    """Only the admin (a superuser) can open the page. Everyone else gets a 'not found'."""

    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if not (request.user.is_authenticated and request.user.is_superuser):
            raise Http404
        return view(request, *args, **kwargs)

    return wrapper


@login_required
def wallet_page(request):
    wallet, _ = Wallet.objects.get_or_create(user=request.user)
    transactions = wallet.transactions.all()[:20]
    context = {
        "wallet": wallet,
        "total": wallet.available + wallet.held,
        "transactions": transactions,
    }
    return render(request, "wallet/wallet.html", context)


@superuser_only
def audit_page(request):
    period = request.GET.get("period", "all")
    if period not in PERIODS:
        period = "all"
    context = {"r": build_report(period), "periods": PERIODS, "period": period}
    return render(request, "wallet/audit.html", context)