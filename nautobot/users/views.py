from http import HTTPStatus
import logging

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import (
    BACKEND_SESSION_KEY,
    login as auth_login,
    logout as auth_logout,
    update_session_auth_hash,
)
from django.core.exceptions import ObjectDoesNotExist
from django.db import transaction
from django.http import HttpResponse, HttpResponseForbidden, HttpResponseRedirect
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.utils.encoding import iri_to_uri
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.timezone import get_default_timezone_name
from django.views.decorators.debug import sensitive_post_parameters
from django.views.generic import View

from nautobot.core.choices import NautobotEditionChoices
from nautobot.core.constants import NAUTOBOT_EDITION_URLS
from nautobot.core.events import publish_event
from nautobot.core.forms import ConfirmationForm
from nautobot.core.ui.titles import Titles
from nautobot.core.utils.config import get_nautobot_edition, get_settings_or_config
from nautobot.core.views.generic import GenericView
from nautobot.core.views.utils import get_add_another_url
from nautobot.users.utils import serialize_user_without_config_and_views

from ..core.views.mixins import GetReturnURLMixin
from .forms import (
    AdvancedProfileSettingsForm,
    LoginForm,
    NavbarFavoritesAddForm,
    NavbarFavoritesRemoveForm,
    NavbarFavoritesReorderForm,
    PasswordChangeForm,
    PreferenceProfileSettingsForm,
    TokenForm,
)
from .models import Token

#
# Login/logout
#


class LoginView(View):
    """
    Perform user authentication via the web UI.
    """

    template_name = "login.html"

    @method_decorator(sensitive_post_parameters("password"))
    def dispatch(self, *args, **kwargs):
        return super().dispatch(*args, **kwargs)

    def show_edition_badge(self, edition):
        """Show the edition badge only for a commercial edition with no custom branding logo overriding the stock logo."""
        has_custom_logo = bool(settings.BRANDING_FILEPATHS.get("logo"))
        is_commercial_edition = edition in NautobotEditionChoices.COMMERCIAL_EDITIONS
        return is_commercial_edition and not has_custom_logo

    def get(self, request):
        form = LoginForm(request)

        if request.user.is_authenticated:
            logger = logging.getLogger("nautobot.auth.login")
            return self.redirect_to_next(request, logger)

        edition = get_nautobot_edition()
        edition_display = NautobotEditionChoices.as_dict().get(edition, edition)
        is_commercial_edition = edition in NautobotEditionChoices.COMMERCIAL_EDITIONS

        return render(
            request,
            self.template_name,
            {
                "form": form,
                "title": "Login",
                "nautobot_edition": edition_display,
                "is_commercial_edition": is_commercial_edition,
                "edition_url": NAUTOBOT_EDITION_URLS.get(edition, "https://nautobot.com"),
                "show_edition_badge": self.show_edition_badge(edition),
            },
        )

    def post(self, request):
        logger = logging.getLogger("nautobot.auth.login")
        form = LoginForm(request, data=request.POST)

        if form.is_valid():
            logger.debug("Login form validation was successful")

            # Authenticate user
            user = form.get_user()
            auth_login(request, form.get_user())
            messages.info(request, f"Logged in as {request.user}.")
            payload = serialize_user_without_config_and_views(user)
            publish_event(topic="nautobot.users.user.login", payload=payload)

            return self.redirect_to_next(request, logger)

        else:
            logger.debug("Login form validation failed")

        edition = get_nautobot_edition()
        edition_display = NautobotEditionChoices.as_dict().get(edition, edition)
        is_commercial_edition = edition in NautobotEditionChoices.COMMERCIAL_EDITIONS

        return render(
            request,
            self.template_name,
            {
                "form": form,
                "title": "Login",
                "nautobot_edition": edition_display,
                "is_commercial_edition": is_commercial_edition,
                "edition_url": NAUTOBOT_EDITION_URLS.get(edition, "https://nautobot.com"),
                "show_edition_badge": self.show_edition_badge(edition),
            },
        )

    def redirect_to_next(self, request, logger):
        if request.method == "POST":
            redirect_to = request.POST.get("next", reverse("home"))
        else:
            redirect_to = request.GET.get("next", reverse("home"))

        if redirect_to and not url_has_allowed_host_and_scheme(url=redirect_to, allowed_hosts=request.get_host()):
            logger.warning(f"Ignoring unsafe 'next' URL passed to login form: {redirect_to}")
            redirect_to = reverse("home")

        logger.debug(f"Redirecting user to {redirect_to}")
        return HttpResponseRedirect(iri_to_uri(redirect_to))


# TODO: The LogoutView should inherit from `LoginRequiredMixin` or `GenericView`
#   to prevent unauthenticated users from accessing the logout page.
#   However, using `LoginRequiredMixin` or `GenericView` as-is currently redirects
#   users to the login page with `?next=/logout/`, which is not desired.
class LogoutView(View):
    """
    Deauthenticate a web user.
    """

    def get(self, request):
        # Log out the user
        if request.user.is_authenticated:
            payload = serialize_user_without_config_and_views(request.user)
            publish_event(topic="nautobot.users.user.logout", payload=payload)
        auth_logout(request)
        messages.info(request, "You have logged out.")

        # Delete session key cookie (if set) upon logout
        response = HttpResponseRedirect(reverse("home"))
        response.delete_cookie("session_key")

        return response


#
# User profiles
#


def is_django_auth_user(request):
    return request.session.get(BACKEND_SESSION_KEY, None) == "nautobot.core.authentication.ObjectPermissionBackend"


class ProfileView(GenericView):
    template_name = "users/profile.html"
    view_titles = Titles(titles={"*": "User Profile"})

    def get(self, request):
        return render(
            request,
            self.template_name,
            {
                "is_django_auth_user": is_django_auth_user(request),
                "active_tab": "profile",
                "view_titles": self.get_view_titles(),
                "breadcrumbs": self.get_breadcrumbs(),
            },
        )


class UserConfigView(GenericView):
    template_name = "users/preferences.html"
    view_titles = Titles(titles={"*": "User Preferences"})

    def get(self, request):
        initial = {}
        initial["timezone"] = request.user.get_config("timezone", get_default_timezone_name())
        form = PreferenceProfileSettingsForm(initial=initial)
        preferences = request.user.all_config()

        return render(
            request,
            self.template_name,
            {
                "preferences": preferences,
                "form": form,
                "active_tab": "preferences",
                "is_django_auth_user": is_django_auth_user(request),
                "view_titles": self.get_view_titles(),
                "breadcrumbs": self.get_breadcrumbs(),
            },
        )

    def post(self, request):
        is_preference_update_post = "_update_preference_form" in request.POST
        if is_preference_update_post:
            form = PreferenceProfileSettingsForm(request.POST)
            if form.is_valid():
                response = redirect("user:preferences")
                if timezone := form.cleaned_data["timezone"]:
                    request.user.set_config("timezone", str(timezone), commit=True)
                return response

            return render(
                request,
                self.template_name,
                {
                    "preferences": request.user.all_config(),
                    "form": form,
                    "active_tab": "preferences",
                    "is_django_auth_user": is_django_auth_user(request),
                },
            )

        else:
            user = request.user
            data = user.all_config()

            # Delete selected preferences
            for key in request.POST.getlist("pk"):
                if key in data:
                    user.clear_config(key)
            user.save()
            messages.success(request, "Your preferences have been updated.")

            return redirect("user:preferences")


class UserNavbarFavoritesModalView(GetReturnURLMixin, GenericView):
    def get(self, request):
        if request.headers.get("HX-Request", False):
            form = NavbarFavoritesAddForm(
                initial={"link": request.GET.get("link", ""), "name": request.GET.get("name", "")},
                auto_id="favorite_id_%s",
            )
            return render(request, "modals/inc/favorite_form.html", {"navbar_favorites_add_form": form})

        return redirect(self.get_return_url(request))


class UserNavbarFavoritesAddView(GetReturnURLMixin, GenericView):
    def post(self, request):
        if request.headers.get("HX-Request", False):
            form = NavbarFavoritesAddForm(request.POST, user=request.user, auto_id="favorite_id_%s")
            if form.is_valid():
                navbar_favorites = request.user.get_config("navbar_favorites", [])
                navbar_favorites.append(form.cleaned_data)
                request.user.set_config("navbar_favorites", navbar_favorites, commit=True)

                return render(
                    request,
                    "inc/nav_menu.html",
                    status=HTTPStatus.CREATED,
                )

            response = render(
                request,
                "modals/inc/favorite_form.html",
                {"navbar_favorites_add_form": form},
                status=HTTPStatus.BAD_REQUEST,
            )
            # The request asks for the favorites flyout, which is of no use when the form did not validate. Redirect
            # the swap into the modal instead, so it stays open and shows what went wrong. Clearing the selection
            # matters as well, as the form asks for a flyout this response does not carry, which would otherwise
            # leave nothing to swap in. The error status keeps the client from treating this as a completed add,
            # which would close the modal.
            response["HX-Retarget"] = "#modal-content-container"
            response["HX-Reselect"] = "unset"
            response["HX-Reswap"] = "innerHTML"

            return response

        return redirect(self.get_return_url(request))


class UserNavbarFavoritesDeleteView(GetReturnURLMixin, GenericView):
    def post(self, request):
        if request.headers.get("HX-Request", False):
            form = NavbarFavoritesRemoveForm(request.POST)
            if form.is_valid():
                navbar_favorites = request.user.get_config("navbar_favorites", [])
                removed_link = form.cleaned_data["link"]
                navbar_favorites = [item for item in navbar_favorites if item.get("link", "") != removed_link]
                request.user.set_config("navbar_favorites", navbar_favorites, commit=True)

                return render(
                    request,
                    "inc/nav_menu.html",
                    status=HTTPStatus.OK,
                )

        return redirect(self.get_return_url(request))


class UserNavbarFavoritesReorderView(GetReturnURLMixin, GenericView):
    def post(self, request):
        if request.headers.get("HX-Request", False):
            form = NavbarFavoritesReorderForm(request.POST)
            if form.is_valid():
                favorites_by_link = {favorite.get("link"): favorite for favorite in request.user.navbar_favorites}
                # `link` as key, while iterating over a concatenated list of posted and stored links, prioritizes the
                # posted order, collapses duplicates, and appends any potential omissions to the end.
                reordered = {
                    link: favorites_by_link[link]
                    for link in [*form.cleaned_data["ordered_links"], *favorites_by_link]
                    if link in favorites_by_link
                }

                request.user.set_config("navbar_favorites", list(reordered.values()), commit=True)

                return HttpResponse(status=HTTPStatus.NO_CONTENT)

        return redirect(self.get_return_url(request))


class ChangePasswordView(GenericView):
    template_name = "users/change_password.html"
    view_titles = Titles(titles={"*": "Change Password"})

    RESTRICTED_NOTICE = "Remotely authenticated user credentials cannot be changed within Nautobot."

    def get(self, request):
        # Non-Django authentication users cannot change their password here
        if not is_django_auth_user(request):
            messages.warning(
                request,
                self.RESTRICTED_NOTICE,
            )
            return redirect("user:profile")

        form = PasswordChangeForm(user=request.user)

        return render(
            request,
            self.template_name,
            {
                "form": form,
                "active_tab": "change_password",
                "is_django_auth_user": is_django_auth_user(request),
                "view_titles": self.get_view_titles(),
                "breadcrumbs": self.get_breadcrumbs(),
            },
        )

    def post(self, request):
        # Non-Django authentication users cannot change their password here
        if not is_django_auth_user(request):
            messages.warning(
                request,
                self.RESTRICTED_NOTICE,
            )
            return redirect("user:profile")

        form = PasswordChangeForm(user=request.user, data=request.POST)
        if form.is_valid():
            form.save()
            update_session_auth_hash(request, form.user)
            messages.success(request, "Your password has been changed successfully.")
            payload = serialize_user_without_config_and_views(request.user)
            publish_event(topic="nautobot.users.user.change_password", payload=payload)
            return redirect("user:profile")

        return render(
            request,
            self.template_name,
            {
                "form": form,
                "active_tab": "change_password",
                "is_django_auth_user": is_django_auth_user(request),
            },
        )


#
# API tokens
#


class TokenListView(GenericView):
    view_titles = Titles(titles={"*": "API Tokens"})

    def get(self, request):
        tokens = Token.objects.with_sensitive_fields("key").filter(user=request.user)

        return render(
            request,
            "users/api_tokens.html",
            {
                "tokens": tokens,
                "active_tab": "api_tokens",
                "is_django_auth_user": is_django_auth_user(request),
                "view_titles": self.get_view_titles(),
                "breadcrumbs": self.get_breadcrumbs(),
            },
        )


class TokenEditView(GenericView):
    @staticmethod
    def _get_action(pk):
        return "change" if pk is not None else "add"

    @staticmethod
    def _get_token(request, pk):
        return get_object_or_404(
            Token.objects.with_sensitive_fields("key").restrict(request.user, "change").filter(user=request.user),
            pk=pk,
        )

    def get(self, request, pk=None):
        if not request.user.has_perm(f"users.{self._get_action(pk)}_token"):
            return HttpResponseForbidden()
        if pk is not None:
            token = self._get_token(request, pk)
        else:
            token = Token(user=request.user)

        form = TokenForm(instance=token)

        return render(
            request,
            "generic/object_create.html",
            {
                "obj": token,
                "obj_type": token._meta.verbose_name,
                "form": form,
                "return_url": reverse("user:token_list"),
                "editing": token.present_in_database,
            },
        )

    def post(self, request, pk=None):
        action = self._get_action(pk)
        if not request.user.has_perm(f"users.{action}_token"):
            return HttpResponseForbidden()
        if pk is not None:
            token = self._get_token(request, pk)
            form = TokenForm(request.POST, instance=token)
        else:
            token = Token()
            form = TokenForm(request.POST)

        if form.is_valid():
            token = form.save(commit=False)
            token.user = request.user
            try:
                with transaction.atomic():
                    token.save()
                    # The saved token must still satisfy the user's token permission constraints.
                    Token.objects.restrict(request.user, action).get(pk=token.pk)
            except ObjectDoesNotExist:
                form.add_error(None, "Token save failed due to object-level permissions violation")
            else:
                msg = f"Modified token {token}" if pk else f"Created token {token}"
                messages.success(request, msg)

                if "_addanother" in request.POST:
                    return redirect(get_add_another_url(request))
                return redirect("user:token_list")

        return render(
            request,
            "generic/object_create.html",
            {
                "obj": token,
                "obj_type": token._meta.verbose_name,
                "form": form,
                "return_url": reverse("user:token_list"),
                "editing": token.present_in_database,
            },
        )


class TokenDeleteView(GenericView):
    def get(self, request, pk):
        if not request.user.has_perm("users.delete_token"):
            return HttpResponseForbidden()
        token = get_object_or_404(Token.objects.restrict(request.user, "delete").filter(user=request.user), pk=pk)
        initial_data = {
            "return_url": reverse("user:token_list"),
        }
        form = ConfirmationForm(initial=initial_data)

        return render(
            request,
            "generic/object_destroy.html",
            {
                "obj": token,
                "obj_type": token._meta.verbose_name,
                "form": form,
                "return_url": reverse("user:token_list"),
            },
        )

    def post(self, request, pk):
        if not request.user.has_perm("users.delete_token"):
            return HttpResponseForbidden()
        token = get_object_or_404(Token.objects.restrict(request.user, "delete").filter(user=request.user), pk=pk)
        form = ConfirmationForm(request.POST)
        if form.is_valid():
            token.delete()
            messages.success(request, "Token deleted")
            return redirect("user:token_list")

        return render(
            request,
            "generic/object_destroy.html",
            {
                "obj": token,
                "obj_type": token._meta.verbose_name,
                "form": form,
                "return_url": reverse("user:token_list"),
            },
        )


#
# Advanced Profile Settings
#


class AdvancedProfileSettingsEditView(GenericView):
    template_name = "users/advanced_settings_edit.html"
    view_titles = Titles(titles={"*": "Advanced Settings"})

    def get(self, request):
        # Request profiling is not active, even if enabled on the session, while it is globally disabled
        silk_record_requests = request.session.get("silk_record_requests", False) and bool(
            get_settings_or_config("ALLOW_REQUEST_PROFILING")
        )
        form = AdvancedProfileSettingsForm(initial={"request_profiling": silk_record_requests})

        return render(
            request,
            self.template_name,
            {
                "form": form,
                "active_tab": "advanced_settings",
                "return_url": reverse("user:advanced_settings_edit"),
                "is_django_auth_user": is_django_auth_user(request),
                "view_titles": self.get_view_titles(),
                "breadcrumbs": self.get_breadcrumbs(),
            },
        )

    def post(self, request):
        form = AdvancedProfileSettingsForm(request.POST)

        if form.is_valid():
            silk_record_requests = form.cleaned_data["request_profiling"]

            # Set the value for `silk_record_requests` in the session
            request.session["silk_record_requests"] = silk_record_requests

            if silk_record_requests:
                msg = "Enabled request profiling for the duration of the login session."
            else:
                msg = "Disabled request profiling."
            messages.success(request, msg)

        return render(
            request,
            self.template_name,
            {
                "form": form,
                "active_tab": "advanced_settings",
                "return_url": reverse("user:advanced_settings_edit"),
                "is_django_auth_user": is_django_auth_user(request),
            },
        )
