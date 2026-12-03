# Single Sign On

Nautobot supports several different authentication mechanisms including OAuth (1 and 2), OpenID, SAML, and others.
To accomplish this, Nautobot comes preinstalled with the [`social-auth-app-django`](https://python-social-auth.readthedocs.io/en/latest/configuration/django.html) Python module.

This module supports several [authentication backends](https://python-social-auth.readthedocs.io/en/latest/backends/index.html) by default including:

* Google
* Microsoft Azure Active Directory
* Okta
* [And many more...](https://python-social-auth.readthedocs.io/en/latest/backends/index.html#supported-backends)

## Installation

!!! warning
    Unless otherwise noted, all remaining steps in this document should all be performed as the `nautobot` user!

    Hint: Use `sudo -iu nautobot`

### Install Dependencies for OIDC or SAML

If you are using OpenID Connect or SAML you will also need to install the extra dependencies for those. These are grouped together under the `sso` Python extra for Nautobot and so can be easily installed with a single `pip3` command.

!!! tip
    You may find that additional system-level dependencies must be installed first so that the specialized Python libraries for XML can be built and compiled for your system. Specifics will vary by your OS, but for example, on Ubuntu, you may need to run:

    ```no-highlight
    sudo apt install -y libxmlsec1-dev libxmlsec1-openssl pkg-config
    ```

Furthermore, due to potential incompatibilities between the precompiled binaries for the `lxml` and `xmlsec` Python packages that this installation will bring in, you need to tell Pip to not install the precompiled binary for either of these packages. Run the following command as the `nautobot` user:

```no-highlight
pip3 install --no-binary=lxml,xmlsec "nautobot[sso]"
```

## Configuration

### Authentication Backends

To use external authentication, you'll need to define `AUTHENTICATION_BACKENDS` in your `nautobot_config.py`.

* Insert the desired external authentication backend as the first item in the list. This step is key to properly redirecting when users click the login button.
* You must also ensure that `nautobot.core.authentication.ObjectPermissionBackend` is always the second item in the list. It is an error to exclude this backend.

!!! note
    It is critical that you include the `ObjectPermissionsBackend` provided by Nautobot after the desired backend so that object-level permissions features can work properly.

For example, if you wanted to use Google OAuth2 as your authentication backend:

```python
AUTHENTICATION_BACKENDS = [
    "social_core.backends.google.GoogleOAuth2",
    "nautobot.core.authentication.ObjectPermissionBackend",
]
```

!!! note
    Many backends have settings specific to that backend that are not covered in this guide. Please consult the documentation for your desired backend linked in the next section.

!!! warning
    You should only enable one social authentication authentication backend. It is technically possible to use multiple backends but we cannot officially support more than one at this time.

### Custom Authentication Backends

The default external authentication supported is [`social-auth-app-django`](https://python-social-auth.readthedocs.io/en/latest/configuration/django.html) as stated above. If you have developed your own external authentication backend, you will need to configure `SOCIAL_AUTH_BACKEND_PREFIX` to use your backend instead and correctly enable the SSO redirect when the login button is clicked. For example, if your custom authentication backend is available at `custom_auth.backends.custom.Oauth2`, you would set things as follows:

```python
SOCIAL_AUTH_BACKEND_PREFIX = "custom_auth.backends"

AUTHENTICATION_BACKENDS = [
    "custom_auth.backends.custom.Oauth2",
    "nautobot.core.authentication.ObjectPermissionBackend",
]
```

In the example above, `SOCIAL_AUTH_BACKEND_PREFIX` was set to `custom_auth.backends` within the `nautobot_config.py` for our custom authentication plugin we created (**custom_auth.backends.custom.Oauth2**). This will enable the SSO redirect for users when they click the login button.

---

### Select your Authentication Backend

You will need to select the correct social authentication module name for your desired method of external authentication. Please see [the official Python Social Auth documentation on supported backends](https://python-social-auth.readthedocs.io/en/latest/backends/index.html#supported-backends) for more the full list of backends and any specific configuration or required settings.

Some common backend module names include:

| Backend | Social Auth Backend Module Name |
|---------|---------------------------------|
| [Microsoft Azure Active Directory](https://python-social-auth.readthedocs.io/en/latest/backends/azuread.html) | `social_core.backends.azuread.AzureADOAuth2` |
| | `social_core.backends.azuread_b2c.AzureADB2COAuth2` |
| | `social_core.backends.azuread_tenant.AzureADTenantOAuth2` |
| | `social_core.backends.azuread_tenant.AzureADV2TenantOAuth2` |
| [Google](https://python-social-auth.readthedocs.io/en/latest/backends/google.html) | `social_core.backends.gae.GoogleAppEngineAuth` |
| | `social_core.backends.google.GoogleOAuth2` |
| | `social_core.backends.google.GoogleOAuth` |
| | `social_core.backends.google_openidconnect.GoogleOpenIdConnect` |
| [Okta](https://python-social-auth.readthedocs.io/en/latest/backends/okta.html) | `social_core.backends.okta.OktaOAuth2` |
| | `social_core.backends.okta_openidconnect.OktaOpenIdConnect` |
| [SAML](https://python-social-auth.readthedocs.io/en/latest/backends/saml.html) | `social_core.backends.saml.SAMLAuth` |

### User Permissions

By default, once authenticated, if the user has never logged in before a new user account will be created for the user.
This new user will not be a member of any group or have any permissions assigned. If you would like to create users with
a default set of permissions there are some additional variables to configure the permissions.

Please see the documentation on [`EXTERNAL_AUTH_DEFAULT_GROUPS`](../../configuration/settings.md#external_auth_default_groups) and [`EXTERNAL_AUTH_DEFAULT_PERMISSIONS`](../../configuration/settings.md#external_auth_default_permissions) for more information.

---

## Configuration Guides

The following guides are provided for some of the most common authentication methods.

### Okta

1. In the Okta admin portal, create a new _Web_ application
2. Configure the application as follows:

    * **Base URIs**: should be the URI of your Nautobot application such as `https://nautobot.example.com`
    * **Login redirect URIs**: should be the Base URI plus `/complete/okta-openidconnect/` such as `https://nautobot.example.com/complete/okta-openidconnect/`
    * **Logout redirect URIs**: should be the Base URI plus `/disconnect/okta-openidconnect/` such as `https://nautobot.example.com/disconnect/okta-openidconnect/`

3. Once the application is configured in Okta, SSO can either be configured with OAuth2 or OpenID Connect (OIDC). When using an organization's authentication server OAuth2 is preferred; with custom Okta authentication backends, use OIDC.

#### Okta - OAuth2

Edit your `nautobot_config.py` as follows:

```python
AUTHENTICATION_BACKENDS = [
    "social_core.backends.okta.OktaOAuth2",
    "nautobot.core.authentication.ObjectPermissionBackend",
]

SOCIAL_AUTH_OKTA_OAUTH2_KEY = "<Client ID from Okta>"
SOCIAL_AUTH_OKTA_OAUTH2_SECRET = "<Client Secret From Okta>"
SOCIAL_AUTH_OKTA_OAUTH2_API_URL = "https://<Okta URL>"
```

#### Okta - OpenID

Edit your `nautobot_config.py` as follows:

```python
AUTHENTICATION_BACKENDS = [
    "social_core.backends.okta_openidconnect.OktaOpenIdConnect",
    "nautobot.core.authentication.ObjectPermissionBackend",
]

SOCIAL_AUTH_OKTA_OPENIDCONNECT_KEY = "<Client ID from Okta>"
SOCIAL_AUTH_OKTA_OPENIDCONNECT_SECRET = "<Client Secret From Okta>"
SOCIAL_AUTH_OKTA_OPENIDCONNECT_API_URL = "https://<Okta URL>/oauth2/<Authentication Server>"
```

The `/default` authentication server can be used for testing, however, it should not be used in production.

#### Okta - SAML

See [Google SAML Prerequisites](#google---saml) for common setup.

Setup SAML in Okta

1. Visit your Okta Admin Dasboard.
2. Create a new application (Create App Integration) and select SAML 2.0.
3. Give you application a name and logo if you choose.
4. Configure the SAML Settings as follows.
    * **Single Sign-on URL**: `https://nautobot.example.com/complete/saml/`
    * **Audience URI**: `https://nautobot.example.com`
    * **Default RelayState**: `okta`
    * **Name ID Format**: `Unspecified`
    * **Application Username**: `Okta Username`
5. Under Attribute Statements, configure the following:
    * `firstName` - Basic - `user.firstName`
    * `lastName` - Basic - `user.lastName`
    * `emailAddress` - Basic `user.email`
6. (Optional) Configure group Attribute statements.
    * `groups` - Basic - Startswith - `nautobot` (example, needs to be adjusted to your environment)
7. Select `internal application` and then `finish`.
8. Don't forget to assign users/groups to the application so they have access.
9. Lastly, look at the `Sign On` tab, then Show Details under Metadata details for detail you will need to configure Nautobot.

Edit your `nautobot_config.py` as follows:

```python
# Django authentication backends
AUTHENTICATION_BACKENDS = [
    "social_core.backends.saml.SAMLAuth",
    "nautobot.core.authentication.ObjectPermissionBackend",
]

# Allow IdP-initiated SAML login via Okta
SOCIAL_AUTH_SAML_ALLOW_IDP_INITIATED = True

# The https FQDN to your Nautobot instance
SOCIAL_AUTH_SAML_SP_ENTITY_ID = "https://nautobot.example.com/"

# X.509 cert/key pair used for host verification are not used for this example because
# Nautobot is directly authenticating itself to Okta. Set them to empty strings.
SOCIAL_AUTH_SAML_SP_PUBLIC_CERT = ""
SOCIAL_AUTH_SAML_SP_PRIVATE_KEY = ""

# A dictionary that contains information about your app. You must specify values for
# English at a minimum.
SOCIAL_AUTH_SAML_ORG_INFO = {
    "en-US": {
        "name": "Nautobot",
        "displayname": "Nautobot",
        "url": "https://nautobot.example.com",
    }
}

# Technical point of contact
SOCIAL_AUTH_SAML_TECHNICAL_CONTACT = {
    "givenName": "Bob Jones",
    "emailAddress": "bob@example.com",
}

# Support point of contact
SOCIAL_AUTH_SAML_SUPPORT_CONTACT = {
    "givenName": "Alice Jenkins",
    "emailAddress": "alice@example.com",
}

# The Issuer URL for Okta from step 9
OKTA_ENTITY_ID = "<Issuer from Okta>"

# The Sign On URL for Okta from step 9
OKTA_SSO_URL = "<Sign On URL from Okta>"

# The Signing Certificate for  Okta from step 9
OKTA_CERTIFICATE = "<Signing Certificate from Okta>"

# The most important setting. List the Entity ID (Issuer), SSO URL (Sign On URL), and x.509 public key certificate
# for each provider that you app wants to support.
SOCIAL_AUTH_SAML_ENABLED_IDPS = {
    "okta": {
        "entity_id": OKTA_ENTITY_ID,
        "url": OKTA_SSO_URL,
        "x509cert": OKTA_CERTIFICATE,
        # These are used to map to User object fields in Nautobot using the Okta
        # attribute statements we configured in step 5 of "Setup SAML in Okta".
        "attr_user_permanent_id": "emailAddress",
        "attr_first_name": "firstName",
        "attr_last_name": "lastName",
        "attr_username": "emailAddress",
        "attr_email": "emailAddress",
    }
}

# Optional: SAML security settings, applied to all SAML requests. For example, setting
# "requestedAuthnContext" to False lets the IdP decide how to authenticate the user,
# so users with an active IdP session are not prompted for credentials again.
SOCIAL_AUTH_SAML_SECURITY_CONFIG = {
    "requestedAuthnContext": False,
}

# Required for correctly redirecting when behind SSL proxy (NGINX). You may or may not need
# these depending on your production deployment. They are provided here just in case.
SECURE_SSL_REDIRECT = True
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
```

!!! warning
    Nautobot currently supports only a single SAML identity provider at a time. Only the first key defined in `SOCIAL_AUTH_SAML_ENABLED_IDPS` is used when building the login URL.

!!! note
    SAML security options (such as `requestedAuthnContext`) are configured in `SOCIAL_AUTH_SAML_SECURITY_CONFIG` and apply to all configured identity providers. These settings are passed through to the underlying [`python3-saml`](https://github.com/SAML-Toolkits/python3-saml) library; the full list of available options is documented under the `security` key in the [python3-saml settings documentation](https://github.com/SAML-Toolkits/python3-saml#settings).

!!! tip
    Since Nautobot 3.2.11, which updated to use `social-auth-core` v7.x, IdP-initiated SAML login is disabled by default unless you configure `SOCIAL_AUTH_SAML_ALLOW_IDP_INITIATED = True` in `nautobot_config.py`. If you get an error like `SAML login failed: missing AuthnRequest ID` when logging in, you may be missing this configuration.

#### Login with Okta SAML

Note the provider entry we configured in `SOCIAL_AUTH_SAML_ENABLED_IDPS` as `"okta"`. This will be used to login, passed in the login POST request as `"idp=okta"`.

This should be the URL that is mapped to the "Continue with SSO" button on the login page when you navigate to Nautobot in your browser. Clicking this link should automatically redirect you to Okta, log you in and redirect you back to the Nautobot home page. Your email address will also be your username.

Be sure to configure `EXTERNAL_AUTH_DEFAULT_GROUPS` and `EXTERNAL_AUTH_DEFAULT_PERMISSIONS` next.

#### Okta - Additional Scopes

It is possible to get additional OAuth scopes from okta by adding them to the `SOCIAL_AUTH_{BACKEND}_SCOPE` list. For example to get the `groups` scope from Okta using OAuth2 add the following to your `nautobot_config.py`:

```python
SOCIAL_AUTH_OKTA_OAUTH2_SCOPE = ["groups"]
```

for OpenID:

```python
SOCIAL_AUTH_OKTA_OPENIDCONNECT_SCOPE = ["groups"]
```

In order to use this returned scope a custom function needs to be written and added to the `SOCIAL_AUTH_PIPELINE` as described in the [`python-social-auth` authentication pipeline documentation](https://python-social-auth.readthedocs.io/en/stable/pipeline.html).

A group syncing function is provided and but needs to be configured. See [Group Syncing](#group-syncing).

### Google

#### Google - OAuth2

The following instructions guide you through the process of configuring Google for OAuth2 authentication.

!!! important
    Please note there is further guidance provided by [`python-social-auth`](https://python-social-auth.readthedocs.io/en/latest/backends/google.html#google-oauth2) as well as [Google](https://developers.google.com/identity/protocols/oauth2?csw=1). For more information please utilize these additional resources.

1. In the [Google API Console](https://console.developers.google.com/) create a new project or select an existing one.
2. Select _OAuth consent screen_ from the menu on the left side of the page
3. For _User Type_ select _Internal_ and click _Create_.
4. Configure as follows:

    * **App name**: Acme Corp Nautobot
    * **User support email**: select an email
    * **App logo**: The Nautobot logo can be found at `nautobot/project-static/img/nautobot_logo.png`

5. Click _Save and Continue_
6. No additional scopes are needed click _Save and Continue_
7. Select _Credentials_ from the menu on the left side of the page
8. Click _+ Create Credentials_ at the top of the page and select _OAuth client ID_
9. Configure as follows:

    * **Application type**: Web application
    * **Name**: Nautobot
    * **Authorized redirect URIs**: should be the Nautobot URL plus `/complete/google-oauth2/` for example `https://nautobot.example.com/complete/google-oauth2/`

10. Click Create
11. Edit your `nautobot_config.py` as follows:

```python
AUTHENTICATION_BACKENDS = [
    "social_core.backends.google.GoogleOAuth2",
    "nautobot.core.authentication.ObjectPermissionBackend",
]

SOCIAL_AUTH_GOOGLE_OAUTH2_KEY = "<Client ID from Google>"
SOCIAL_AUTH_GOOGLE_OAUTH2_SECRET = "<Secret ID from Google>"
SOCIAL_AUTH_GOOGLE_OAUTH2_SCOPE = ["openid"]
```

#### Google - SAML

This guide will walk you through configuring Nautobot to authenticate using SAML with Google as the identity provider.

!!! important
    Please note that there is further guidance provided by [`python-social-auth`](https://python-social-auth.readthedocs.io/en/latest/backends/saml.html) and [Google](https://support.google.com/a/answer/6087519?hl=en). For more information please utilize these additional resources.

##### Prerequisites

!!! warning
    SAML will not work without end-to-end encryption. These requirements are not flexible.

Before you begin you will need the following:

* The fully-qualified domain name (FQDN) of your Nautobot host must be registered in DNS. For this example we will be using `nautobot.example.com`.
* A valid publicly trusted SSL certificate matching the FQDN of your host. You _cannot_ use a self-signed certificate. Google validates this certificate to assert authenticity of SAML authentication requests.
* The name and email address for a technical point of contact. For this example we will use `Bob Jones, bob@example.com`.
* The name and email address for a support point of contact. For this example we will use `Alice Jenkins, alice@example.com.`

##### Setup SAML in Google

1. Visit the [Web and mobile apps](https://admin.google.com/ac/apps/unified) console in the Google Admin dashboard.
2. Follow Google's official document to [Set up your own custom SAML application](https://support.google.com/a/answer/6087519?hl=en), pausing at step 6.
3. From step 6 of the instructions, capture the **SSO URL**, **Entity ID**, and **Certificate**. You will use these in later steps to configure Nautobot. Each of these will be referred to as `GOOGLE_SSO_URL`, `GOOGLE_ENTITY_ID`, and `GOOGLE_CERTIFICATE` respectively.
4. Skip step 7 in the instructions, as that does not apply here because we will be configuring Nautobot directly.
5. For step 9 of the instructions under _Service provider details_, provide the following
    * **ACS URL**: `https://nautobot.example.com/complete/saml/`
    * **Entity ID:** `https://nautobot.example.com/`
    * **Start URL:** Leave this field blank
6. Skip step 10 in the instructions, as a signed response is not required.
7. For step 11 of the instructions, under _Name ID_, set the following:
    * **Name ID Format**: Select _EMAIL_
    * **Name ID:** Select _Basic Information > Primary Email_
8. For step 13 of the instructions, on the _Attribute mapping_ page, add the following mappings for _Google Directory attributes_ to _App attributes_:
    * **Primary email** --> `email`
    * **First name** --> `first_name`
    * **Last name** --> `last_name`
9. Click _Finish_

##### Configure Nautobot

There is a lot to configure to inform Nautobot how to integrate with SAML, so please provide the following configuration very carefully. All of these values must be correct in your `nautobot_config.py`.

!!! important
    Refer to the [official Python Social Auth documentation for required SAML configuration](https://python-social-auth.readthedocs.io/en/latest/backends/saml.html#required-configuration) if you run into any issues.

```python
# Django authentication backends
AUTHENTICATION_BACKENDS = [
    "social_core.backends.saml.SAMLAuth",
    "nautobot.core.authentication.ObjectPermissionBackend",
]

# The https FQDN to your Nautobot instance
SOCIAL_AUTH_SAML_SP_ENTITY_ID = "https://nautobot.example.com/"

# X.509 cert/key pair used for host verification are not used for this example because
# Nautobot is directly authenticating itself to Google. Set them to empty strings.
SOCIAL_AUTH_SAML_SP_PUBLIC_CERT = ""
SOCIAL_AUTH_SAML_SP_PRIVATE_KEY = ""

# A dictionary that contains information about your app. You must specify values for
# English at a minimum.
SOCIAL_AUTH_SAML_ORG_INFO = {
    "en-US": {
        "name": "Nautobot",
        "displayname": "Nautobot",
        "url": "https://nautobot.example.com",
    }
}

# Technical point of contact
SOCIAL_AUTH_SAML_TECHNICAL_CONTACT = {
    "givenName": "Bob Jones",
    "emailAddress": "bob@example.com",
}

# Support point of contact
SOCIAL_AUTH_SAML_SUPPORT_CONTACT = {
    "givenName": "Alice Jenkins",
    "emailAddress": "alice@example.com",
}

# The Entity ID URL for Google from step 3
GOOGLE_ENTITY_ID = "<Entity ID from Google>"

# The SSO URL for Google from step 3
GOOGLE_SSO_URL = "<SSO URL from Google>"

# The Certificate for Google from step 3
GOOGLE_CERTIFICATE = "<Certificate from Google>"

# The most important setting. List the Entity ID, SSO URL, and x.509 public key certificate
# for each provider that you app wants to support. We are only supporting Google for this
# example.
SOCIAL_AUTH_SAML_ENABLED_IDPS = {
    "google": {
        "entity_id": GOOGLE_ENTITY_ID,
        "url": GOOGLE_SSO_URL,
        "x509cert": GOOGLE_CERTIFICATE,
        # These are used to map to User object fields in Nautobot using Google
        # attribute fields we configured in step 8 of "Setup SAML in Google".
        "attr_user_permanent_id": "email",
        "attr_first_name": "first_name",
        "attr_last_name": "last_name",
        "attr_username": "email",
        "attr_email": "email",
    }
}

# Required for correctly redirecting when behind SSL proxy (NGINX). You may or may not need
# these depending on your production deployment. They are provided here just in case.
SECURE_SSL_REDIRECT = True
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
```

!!! warning
    Nautobot currently supports only a single SAML identity provider at a time. Only the first key defined in `SOCIAL_AUTH_SAML_ENABLED_IDPS` is used when building the login URL.

##### Enable SAML in Google

Now that you've configured both Google and Nautobot for SAML, you still need to enable SAML for your users in your Google domain.

On Google's official site to [Set up your own custom SAML application](https://support.google.com/a/answer/6087519?hl=en), scroll down to **Turn on your SAML app** and follow the remaining instructions to enable and verify SAML in Google.

##### Login with SAML

Note the provider entry we configured in `SOCIAL_AUTH_SAML_ENABLED_IDPS` as `"google"`. This will be used to login, passed in the login POST request as `"idp=google"`.

This should be the URL that is mapped to the "Continue with SSO" button on the login page when you navigate to Nautobot in your browser. Clicking this link should automatically redirect you to Google, ask you to "Choose an account", log you in and redirect you back to the Nautobot home page. Your email address will also be your username.

---

Be sure to configure [`EXTERNAL_AUTH_DEFAULT_GROUPS`](../../configuration/settings.md#external_auth_default_groups) and [`EXTERNAL_AUTH_DEFAULT_PERMISSIONS`](../../configuration/settings.md#external_auth_default_permissions) next.

---

##### SAML Metadata

If you need to collect SAML metadata from your Nautobot host to provide to the IDP, you can add a simple view to gather and display metadata.

```python
from django.http import HttpResponse
from django.urls import reverse
from django.views.generic import View
from onelogin.saml2.errors import OneLogin_Saml2_Error
from social_django.utils import load_backend, load_strategy


class MetadataView(View):
    """Simple metadata view to display metadata on a nautobot page.
    Import this view into your url file then add a uri path:
    path("metadata/", MetadataView.as_view(), name="metadata"),
    """

    def get(self, request):
        complete_url = reverse("social:complete", args=("saml",))
        saml_backend = load_backend(
            load_strategy(request),
            "saml",
            redirect_uri=complete_url,
        )
        try:
            metadata, errors = saml_backend.generate_metadata_xml()
            if not errors:
                return HttpResponse(content=metadata, content_type="text/xml")
        except OneLogin_Saml2_Error as saml_error:
            config = saml_backend.generate_saml_config()
            return HttpResponse(
                content=f"ERROR: {saml_error}, SAML backend config is {config}",
                content_type="text/plain",
            )
```

### Azure AD

1. In the Azure admin portal, search for and select _Azure Active Directory_.
2. Under _Manage_, select _App registrations -> New registration_.
3. Configure the application as follows:

    * **Name**: This is the user-facing display name for the app.
    * **Supported account types**: This specifies the AD directories that you're allowing to authenticate with this app.
    * **Redirect URIs**: Don't fill this out yet, it will be configured in the following steps.

4. Once the application is configured in Azure, you'll be shown the app registration's _Overview_ page. Please take note of the _Application (client) ID_ for use later. SSO with Azure can either be configured with OAuth2 or OpenID Connect (OIDC). When using an organization's authentication server OAuth2 is preferred; with custom Azure authentication backends, use OIDC.
5. From the App registration page, click on _Authentication_. Under _Platform configurations_, select _Add a platform_ and select _Web_.
6. Click on the _Add a Redirect URI_ link on the page and configure it as follows:

    * **Redirect URIs**: should be the Base URI plus `/complete/azuread-oauth2/` such as `https://nautobot.example.com/complete/azuread-oauth2/`
    * **Redirect URIs with Tenant**: should be the Base URI plus `/complete/azuread-tenant-oauth2/` such as `https://nautobot.example.com/complete/azuread-tenant-oauth2/`

7. Once the Redirect URI is set, the last thing you'll need is to generate a _client secret_. To do so, click on _Certificates & secrets_ and then the _New client secret_ option. At this point you'll need to specify the expiration for the secret. Microsoft recommends less than 12 months with a maximum of 24 months as an option. Ensure you make a note of the secret that's generated for the next step.

8. With the client secret generated, edit your `nautobot_config.py` as follows:

#### Azure AD - OAuth2

If your app is linked to the common tenant, you'll want to edit your `nautobot_config.py` as follows:

```python
AUTHENTICATION_BACKENDS = [
    "social_core.backends.azuread.AzureADOAuth2",
    "nautobot.core.authentication.ObjectPermissionBackend",
]

SOCIAL_AUTH_AZUREAD_OAUTH2_KEY = "<Client ID from Azure>"
SOCIAL_AUTH_AZUREAD_OAUTH2_SECRET = "<Client Secret From Azure>"
```

#### Azure - Tenant Support

If your app is linked to a specific tenant instead of the common tenant, you'll want to edit your `nautobot_config.py` as follows:

```python
AUTHENTICATION_BACKENDS = [
    "social_core.backends.azuread_tenant.AzureADTenantOAuth2",
    "nautobot.core.authentication.ObjectPermissionBackend",
]

SOCIAL_AUTH_AZUREAD_TENANT_OAUTH2_KEY = "<Client ID from Azure>"
SOCIAL_AUTH_AZUREAD_TENANT_OAUTH2_SECRET = "<Client Secret From Azure>"
SOCIAL_AUTH_AZUREAD_TENANT_OAUTH2_TENANT_ID = "<Tenant ID from Azure>"
```

---

With those settings in place your users should be able to authenticate against Azure AD and successfully login to Nautobot. However, that user will not be placed in any groups or given any permissions. In order to do so, you'll need to utilize a script to synchronize the groups passed from Azure to Nautobot after authentication succeeds. Any group permissions will need to be set manually in the Nautobot admin panel.

A group syncing function is provided and but needs to be configured. See [Group Syncing](#group-syncing).

!!! note
    You may need to set `UWSGI_BUFFER_SIZE` to something bigger than the default 4096 bytes in the UWSGI config if you are seeing errors like `invalid request block size` in your application logs (see [the uWSGI documentation](https://uwsgi-docs.readthedocs.io/en/latest/Options.html#buffer-size) for more information)

## Group Syncing

Nautobot can synchronize a user's group memberships from the SSO response each time they log in, and optionally flag members of specific groups as staff or superusers. This works with OAuth2/OIDC providers, where the group claim appears at the top level of the response, as well as with SAML providers, where the group attribute is nested under the SAML assertion's attributes.

+++ 3.2.2 "SAML support"

!!! warning
    Enabling group syncing makes your identity provider the sole authority on a user's group memberships. Every time that user logs in, their Nautobot groups are replaced with the groups from the SSO response, so any group you granted by hand through the UI, the REST API, or a Job is removed at their next login. To grant a group that SSO does not know about, use [`EXTERNAL_AUTH_DEFAULT_GROUPS`](../../configuration/settings.md#external_auth_default_groups) instead, which is reapplied on every request and therefore survives group syncing.

To do so `nautobot.extras.group_sync.group_sync` must be part of `SOCIAL_AUTH_PIPELINE` which can be achieved
by setting the environment variable `NAUTOBOT_SSO_ENABLE_GROUP_SYNC` to `true`. Or by setting
the following in your settings:

```python
SOCIAL_AUTH_PIPELINE = (
    "social_core.pipeline.social_auth.social_details",
    "social_core.pipeline.social_auth.social_names",
    "social_core.pipeline.social_auth.social_uid",
    "social_core.pipeline.social_auth.auth_allowed",
    "social_core.pipeline.social_auth.social_user",
    "social_core.pipeline.user.get_username",
    "social_core.pipeline.user.create_user",
    "social_core.pipeline.social_auth.associate_user",
    "social_core.pipeline.social_auth.load_extra_data",
    "social_core.pipeline.user.user_details",
    "nautobot.extras.group_sync.group_sync",
)
```

You must then enable the scope that will provide your groups in your provider. The default
settings module will read the `NAUTOBOT_SSO_CLAIMS_GROUP` environment variable and use
the default value of `"groups"`. For Azure you should override the value like:

```python
# for Azure
SSO_CLAIMS_GROUP = "roles"
```

```bash
# for Azure (if set via env)
NAUTOBOT_SSO_CLAIMS_GROUP = "roles"
```

Lastly you must configure which groups shall be granted additional permissions as such:

```python
SSO_SUPERUSER_GROUPS = ["Nautobot Admins", "MySuperUsers"]
SSO_STAFF_GROUPS = ["Nautobot Admins"]
```

```bash
# if set via env
NAUTOBOT_SSO_SUPERUSER_GROUPS = "Nautobot Admins,MySuperUsers"
NAUTOBOT_SSO_STAFF_GROUPS = "Nautobot Admins"
```

### Limiting Which Groups Are Synced

+++ 3.2.4

By default every group in the claim is synced, so each one becomes a Nautobot Group. On a shared instance, or with a provider that emits a group for every team in the company, that quickly fills Nautobot with groups nobody uses. Set `SSO_SYNC_GROUPS` to the exact group names you want, and everything else in the claim is ignored:

```python
SSO_SYNC_GROUPS = ["nautobot-ops", "nautobot-neteng"]
```

```bash
# if set via env
NAUTOBOT_SSO_SYNC_GROUPS = "nautobot-ops,nautobot-neteng"
```

Leaving `SSO_SYNC_GROUPS` empty, the default, syncs every group in the claim.

!!! note
    `SSO_SYNC_GROUPS` restricts group _membership_ only. Staff and superuser status is always evaluated against every group in the claim, so a group named in `SSO_SUPERUSER_GROUPS` or `SSO_STAFF_GROUPS` still grants that status even when it is left out of `SSO_SYNC_GROUPS`. That is usually what you want: the group grants the privilege without a matching Nautobot Group being created for it.

If a user's claim contains none of the listed groups, they end up in no Nautobot groups at all, exactly as if the provider had returned an empty claim. Their staff and superuser status still reflects what the claim actually said.

Turning this setting on does not delete Group objects that were created before it, so users stop being members of the now-unlisted groups at their next login, but the empty groups themselves remain for you to clean up.

Because matching is by exact name, this does not cover every case. If you need prefix matching, pattern matching, or anything else, write your own group sync function as described below.

### When the Provider Returns No Groups

+++ 3.2.4

Group syncing is authoritative: on every login, the user's Nautobot group memberships are replaced with exactly the groups named in the claim, and the staff and superuser flags are recalculated from `SSO_STAFF_GROUPS` and `SSO_SUPERUSER_GROUPS`. A user removed from a group at the identity provider therefore loses the corresponding access in Nautobot at their next login.

There are two cases where the provider returns nothing for Nautobot to act on, and they are handled differently:

| Response | Behavior |
| --- | --- |
| The claim is present but empty, for example `{"groups": []}` | The provider has asserted that the user belongs to no groups. All group memberships are removed and the staff and superuser flags are cleared. |
| The claim is absent entirely | Nautobot logs a warning and leaves the user's existing group memberships and staff/superuser status unchanged. |

An absent claim usually means the provider is not releasing the claim at all, either because `SSO_CLAIMS_GROUP` names the wrong claim or because the provider's configuration changed. Since that says nothing either way about what the user is entitled to, Nautobot does not revoke access on the strength of it, which would otherwise lock every user out during a transient provider problem.

!!! warning
    A user therefore keeps whatever access their last successful sync granted them, including staff and superuser status, for as long as the claim stays absent. Watch for `Did not receive a ... claim from SSO` in the Nautobot logs, and treat it as a configuration error to fix rather than a benign message: until it is resolved, group syncing is not actually enforcing anything.

Group syncing also does not remove access granted through [`EXTERNAL_AUTH_DEFAULT_GROUPS`](../../configuration/settings.md#external_auth_default_groups) or [`EXTERNAL_AUTH_DEFAULT_PERMISSIONS`](../../configuration/settings.md#external_auth_default_permissions), which are reapplied on each request.

### Writing Your Own Group Sync Function

The built-in function is intentionally simple: it matches group names exactly. If you need prefix or pattern matching, want to flatten nested groups, need to reshape a claim your provider emits in an unusual format, or want to map provider group names onto different Nautobot group names, write your own function and use it in place of the built-in one.

Group syncing is an ordinary [`python-social-auth` pipeline function](https://python-social-auth.readthedocs.io/en/stable/pipeline.html). Yours needs to accept the same arguments:

```python
def group_sync(uid, user=None, response=None, *args, **kwargs):
    """Sync the user's groups from the SSO response."""
```

`uid` is the user identifier from the provider, `user` is the Nautobot user (which may be `None`), and `response` is the data returned by the backend. Both `user` and `response` may be absent depending on where the pipeline stopped, so check them before use.

Where your groups live in `response` depends on the protocol. OAuth2 and OIDC providers put the claim at the top level, so `response["groups"]`, while SAML providers nest assertion attributes, so `response["attributes"]["groups"]`. `nautobot.extras.group_sync.group_sync` handles both and is a good starting point to copy.

Setting `NAUTOBOT_SSO_ENABLE_GROUP_SYNC` to `true` installs the built-in function, so to use your own, set `SOCIAL_AUTH_PIPELINE` explicitly and put your dotted path in the final position instead:

```python
SOCIAL_AUTH_PIPELINE = (
    "social_core.pipeline.social_auth.social_details",
    "social_core.pipeline.social_auth.social_names",
    "social_core.pipeline.social_auth.social_uid",
    "social_core.pipeline.social_auth.auth_allowed",
    "social_core.pipeline.social_auth.social_user",
    "social_core.pipeline.user.get_username",
    "social_core.pipeline.user.create_user",
    "social_core.pipeline.social_auth.associate_user",
    "social_core.pipeline.social_auth.load_extra_data",
    "social_core.pipeline.user.user_details",
    "my_custom_module.group_sync.group_sync",
)
```

Your module needs to be importable by Nautobot, which means shipping it as part of a Nautobot App or installing it as a standalone Python module in the same environment. The `SSO_CLAIMS_GROUP`, `SSO_STAFF_GROUPS`, `SSO_SUPERUSER_GROUPS`, and `SSO_SYNC_GROUPS` settings are only read by the built-in function, so your own function is free to read them, ignore them, or define settings of its own.

!!! warning
    Your function is responsible for revoking access as well as granting it. A function that only ever adds groups will leave users holding access after the identity provider takes it away, and the same applies to the `is_staff` and `is_superuser` flags. Decide deliberately what should happen when the claim is empty or missing entirely, and see [When the Provider Returns No Groups](#when-the-provider-returns-no-groups) for the trade-off the built-in function makes.
