"""Adressen von Swiftsuite.

Die eigentlichen Seiten stehen in erp/urls.py. Hier kommen nur die
Verwaltung (Django-Admin), der Sprachumschalter und die Abmeldung dazu.
"""
from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.contrib.auth.decorators import login_not_required
from django.urls import include, path
from django.views.i18n import set_language

urlpatterns = [
    path('admin/', admin.site.urls),
    # Sprachumschalter. Er muss auch ohne Anmeldung funktionieren, weil die
    # Sprache schon auf der Anmeldeseite gewählt werden kann.
    path('i18n/setlang/', login_not_required(set_language), name='set_language'),
    path('abmelden/', auth_views.LogoutView.as_view(), name='abmelden'),
    path('', include('erp.urls')),
]
