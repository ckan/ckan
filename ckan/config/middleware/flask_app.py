from __future__ import annotations

import os
import sys
import time
import importlib
import inspect
import pkgutil
import logging

from logging.handlers import SMTPHandler
from urllib.parse import urlparse
from typing import Any, Optional, cast

from flask import Blueprint, send_from_directory, current_app
from flask.ctx import _AppCtxGlobals
from flask.json.tag import TaggedJSONSerializer
from flask_session import Session
from flask_session.base import Serializer as FlaskSessionSerializer

from werkzeug.exceptions import (
    default_exceptions,
    HTTPException,
    Unauthorized,
    Forbidden
)

from flask_babel import Babel

from flask_login import LoginManager
from flask_wtf.csrf import CSRFProtect, generate_csrf, csrf_meta_tag
from ckan.common import current_user, config_declaration

import ckan.model as model
from ckan.config.declaration import Flag
from ckan.lib import base
from ckan.lib import helpers as h
from ckan.lib import jinja_extensions
from ckan.lib import i18n
from ckan.lib.flask_multistatic import MultiStaticFlask
from ckan.common import config, g, request, ungettext
from ckan.config.middleware.common_middleware import (
    RootPathMiddleware,
    CKANSecureCookieSessionInterface,
    CKANRedisSessionInterface,
)
import ckan.lib.api_token as api_token
import ckan.lib.app_globals as app_globals
import ckan.lib.plugins as lib_plugins

from ckan.lib.webassets_tools import get_webassets_path
from ckan.lib.i18n import get_locales_from_config

from ckan.plugins import (
    PluginImplementations,
    IBlueprint, IMiddleware, ITranslation, IAuthenticator,
)

from ckan.views import (identify_user,
                        set_cors_headers_for_response,
                        set_controller_and_action,
                        set_cache_control_headers_for_response,
                        set_ckan_current_url,
                        )
from ckan.types import CKANApp, Response, Request


log = logging.getLogger(__name__)

class CSRFProtectPerRequest(CSRFProtect):
    """ Following Flask-WTF csrf.CSRFProtect, provide for exemption
    for the current request

    We need to extend this class because of the way we are using csrf.exempt().
    That method is not really meant to be used a per-request basis. Our custom
    code is just the `exempt_this_request()` method and the code marked below
    in the `init_app()` method.

    """

    def exempt_this_request(self):
        """Mark this request to be excluded from CSRF protection.

        ::
            csrf.exempt_this_request()

        """

        g._csrf_exempt_view = True

    def init_app(self, app: Any):
        app.extensions["csrf"] = self

        app.config.setdefault("WTF_CSRF_ENABLED", True)
        app.config.setdefault("WTF_CSRF_CHECK_DEFAULT", True)
        app.config["WTF_CSRF_METHODS"] = set(
            app.config.get("WTF_CSRF_METHODS", ["POST", "PUT", "PATCH", "DELETE"])
        )
        app.config.setdefault("WTF_CSRF_FIELD_NAME", "csrf_token")
        app.config.setdefault("WTF_CSRF_HEADERS", ["X-CSRFToken", "X-CSRF-Token"])
        app.config.setdefault("WTF_CSRF_META_NAME", "csrf-token")
        app.config.setdefault("WTF_CSRF_TIME_LIMIT", 3600)
        app.config.setdefault("WTF_CSRF_SSL_STRICT", True)

        app.jinja_env.globals["csrf_token"] = generate_csrf
        app.context_processor(lambda: {
            "csrf_token": generate_csrf,
            "csrf_meta_tag": csrf_meta_tag,
        })

        @app.before_request
        def csrf_protect(): # type: ignore

            """
            Start custom code
            """
            if getattr(g, "_csrf_exempt_view", False):
                return
            """
            End custom code
            """

            if not app.config["WTF_CSRF_ENABLED"]:
                return

            if not app.config["WTF_CSRF_CHECK_DEFAULT"]:
                return

            if request.method not in app.config["WTF_CSRF_METHODS"]:
                return

            if not request.endpoint:
                return

            if app.blueprints.get(request.blueprint) in self._exempt_blueprints:
                return

            view = app.view_functions.get(request.endpoint)
            dest = f"{view.__module__}.{view.__name__}"

            if dest in self._exempt_views:
                return

            self.protect()


csrf = CSRFProtectPerRequest()


class CKANJsonSessionSerializer(TaggedJSONSerializer, FlaskSessionSerializer):
    """Adapter of flask's serializer for flask-session.

    This serializer is used instead of MsgPackSerializer from flask-session,
    because the latter cannot handle Markup and raises an exception when flash
    message with HTML added to session.
    """
    def encode(self, session: CKANSession) -> bytes:
        """Serialize the session data."""
        return self.dumps(session).encode()

    def decode(self, serialized_data: bytes) -> Any:
        """Deserialize the session data."""
        try:
            return self.loads(serialized_data.decode())
        except UnicodeDecodeError:
            log.info(
                "Unable to decode session data, X-Forward-For/remote_addr: %s, "
                "dropping: %s ",
                request.headers.get('X-Forwarded-For',
                                    request.remote_addr),
                serialized_data)


class CKANSession(Session):
    def _get_interface(self, app: CKANApp):
        """Initialize session interface.

        We use our own classes for these interfaces:
            * cookie: to support persistent sessions
            * redis: to be able use the value of ckan.redis.url

        In addition, all flask-session backends(any backend other from
        `cookie`) have their MsgPack serializer replaced with flask's
        TaggedJSONSerializer to support storing Markup(flash messages) and
        datetime object inside session.
        """
        session_type = app.config["SESSION_TYPE"]
        if session_type == "cookie":
            return CKANSecureCookieSessionInterface(app)

        if session_type == "redis":
            interface = CKANRedisSessionInterface(app)
        else:
            interface = super()._get_interface(app)

        interface.serializer = CKANJsonSessionSerializer()  # type: ignore
        return interface


class I18nMiddleware:
    def __init__(self, app: Any):
        self.app = app

    def __call__(self, environ: Any, start_response: Any) -> Any:
        handle_i18n(environ)
        return self.app(environ, start_response)


def handle_i18n(environ: dict[str, Any]) -> None:
    '''
    Strips the locale code from the requested url
    (eg '/sk/about' -> '/about') and sets environ variables for the
    language selected:

        * CKAN_LANG is the language code eg en, fr
        * CKAN_LANG_IS_DEFAULT is set to True or False
        * CKAN_CURRENT_URL is set to the current application url
    '''
    locale_list = get_locales_from_config()
    default_locale = config.get('ckan.locale_default')

    # We only update once for a request so we can keep
    # the language and original url which helps with 404 pages etc
    if 'CKAN_LANG' not in environ:
        path_parts = environ['PATH_INFO'].split('/')
        if len(path_parts) > 1 and path_parts[1] in locale_list:
            environ['CKAN_LANG'] = path_parts[1]
            environ['CKAN_LANG_IS_DEFAULT'] = False
            # rewrite url
            if len(path_parts) > 2:
                environ['PATH_INFO'] = '/'.join([''] + path_parts[2:])
            else:
                environ['PATH_INFO'] = '/'
        else:
            environ['CKAN_LANG'] = default_locale
            environ['CKAN_LANG_IS_DEFAULT'] = True

        set_ckan_current_url(environ)


def make_flask_stack() -> CKANApp:
    """Create the Flask application and wrap it with all the middlewares.

    This is the main function that builds the Flask app, registers blueprints
    and error handlers, and does all the work that must be done once (unlike
    ``ckan.config.environment.update_config``, which updates application state
    whenever active plugins change).
    """

    root = os.path.dirname(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

    debug: bool = config["debug"]
    testing: bool = config["testing"]
    app = flask_app = CKANFlask(__name__, static_url_path='')

    # Register storage for accessing group images, site logo, etc.
    storage_folder = []
    storage = config.get('ckan.storage_path')
    if storage:
        storage_folder = [os.path.join(storage, 'storage')]

    # Static files folders (core and extensions)
    public_folder = config.get(u'ckan.base_public_folder')
    app.static_folder = config.get(
        'extra_public_paths'
    ).split(',') + config.get('plugin_public_paths', []) + [
        os.path.join(root, public_folder)
    ] + storage_folder

    app.jinja_options = jinja_extensions.get_jinja_env_options()
    app.jinja_env.policies['ext.i18n.trimmed'] = True

    app.debug = debug
    app.testing = testing
    app.template_folder = os.path.join(root, 'templates')
    app.app_ctx_globals_class = CKAN_AppCtxGlobals

    application_root = config["ckan.root_path"] or "/"
    if not application_root.endswith("/"):
        application_root += "/"
    application_root = application_root.replace("/{{LANG}}", "")
    parsed_site_url = urlparse(config["ckan.site_url"])
    config["APPLICATION_ROOT"] = application_root
    config["SERVER_NAME"] = parsed_site_url.netloc
    if parsed_site_url.scheme:
        config["PREFERRED_URL_SCHEME"] = parsed_site_url.scheme

    # Update Flask config with the CKAN values. We use the common config
    # object as values might have been modified on `load_environment`
    app.config.update({
        str(key): config[str(key)]
        for key in config_declaration.iter_options()
        if config_declaration[key].has_flag(Flag.flask)
    })
    app.config["APPLICATION_ROOT"] = config["APPLICATION_ROOT"]
    app.config["SERVER_NAME"] = config["SERVER_NAME"]
    if config.get("PREFERRED_URL_SCHEME"):
        app.config["PREFERRED_URL_SCHEME"] = config["PREFERRED_URL_SCHEME"]

    # Do all the Flask-specific stuff before adding other middlewares
    if debug:
        from flask_debugtoolbar import DebugToolbarExtension
        app.config['DEBUG_TB_INTERCEPT_REDIRECTS'] = False
        debug_ext = DebugToolbarExtension()

        # register path that includes `ckan.site_root` before
        # initializing debug app. In such a way, our route receives
        # higher precedence.

        debug_ext.init_app(app)

        from werkzeug.debug import DebuggedApplication
        app.wsgi_app = DebuggedApplication(app.wsgi_app, True)

    app.wsgi_app = RootPathMiddleware(app.wsgi_app)
    app.wsgi_app = I18nMiddleware(app.wsgi_app)
    CKANSession(app)

    # Add Jinja2 extensions and filters
    app.jinja_env.filters['empty_and_escape'] = \
        jinja_extensions.empty_and_escape

    # globals work in imported and included templates (like snippets)
    # whereas context processors do not
    app.jinja_env.globals.update({
        'h': h.helper_functions,
        'ungettext': ungettext,
        'current_user': current_user,
        'c': g,  # backwards compat. with old Pylons templates
    })

    # Common handlers for all requests
    #
    # flask types do not mention that it's possible to return a response from
    # the `before_request` callback
    app.before_request(ckan_before_request)
    app.after_request(ckan_after_request)

    # Babel
    _ckan_i18n_dir = i18n.get_ckan_i18n_dir()

    pairs = [
        cast("tuple[str, str]", (_ckan_i18n_dir, u'ckan'))
    ] + [
        (p.i18n_directory(), p.i18n_domain())
        for p in PluginImplementations(ITranslation)
    ]

    i18n_dirs, i18n_domains = zip(*pairs)

    app.config[u'BABEL_TRANSLATION_DIRECTORIES'] = ';'.join(i18n_dirs)
    app.config[u'BABEL_DOMAIN'] = ';'.join(i18n_domains)
    app.config[u'BABEL_DEFAULT_TIMEZONE'] = str(h.get_display_timezone())

    Babel(app, locale_selector=get_locale)

    # WebAssets
    _setup_webassets(app)

    # Register Blueprints. First registered wins, so we need to register
    # plugins first to be able to override core blueprints.
    _register_plugins_blueprints(app)
    _register_core_blueprints(app)

    _register_error_handler(app)

    # CSRF
    wtf_key = "WTF_CSRF_SECRET_KEY"
    if not app.config.get(wtf_key):
        config[wtf_key] = app.config[wtf_key] = app.config["SECRET_KEY"]
    app.config["WTF_CSRF_FIELD_NAME"] = config.get('WTF_CSRF_FIELD_NAME')
    app.config["WTF_CSRF_ENABLED"] = config.get("WTF_CSRF_ENABLED")
    app.config["WTF_CSRF_TIME_LIMIT"] = config.get("WTF_CSRF_TIME_LIMIT")
    csrf.init_app(app)

    lib_plugins.register_package_blueprints(app)
    lib_plugins.register_group_blueprints(app)

    # Start other middleware
    for plugin in PluginImplementations(IMiddleware):
        app = plugin.make_middleware(app, config)

    for plugin in PluginImplementations(IMiddleware):
        try:
            app = plugin.make_error_log_middleware(app, config)
        except AttributeError:
            log.critical('Middleware class %s is missing the method'
                         'make_error_log_middleware.',
                         plugin.__class__.__name__)

    # Initialize flask-login
    login_manager = LoginManager()
    login_manager.init_app(flask_app)
    # make anonymous_user an instance of CKAN custom class
    login_manager.anonymous_user = model.AnonymousUser
    # The name of the view to redirect to when the user needs to log in.
    login_manager.login_view = config.get("ckan.auth.login_view")
    login_manager.user_loader(load_user)
    login_manager.request_loader(load_user_from_request)

    # Update the main CKAN config object with the Flask specific keys
    # that were set here or autogenerated
    flask_config_keys = set(flask_app.config.keys()) - set(config.keys())
    for key in flask_config_keys:
        config[key] = flask_app.config[key]

    # Add a reference to the actual Flask app so it's easier to access
    # type_ignore_reason: custom attribute
    app._wsgi_app = flask_app  # type: ignore

    return app


def load_user(user_id: str) -> model.User | model.AnonymousUser | None:
    """
    This callback function is called whenever we need to reload from
    the database the logged in user in the session (ie the cookie).

    Site maintainers can choose to completely ignore cookie based
    authentication for API calls, but that will break existing JS widgets
    that rely on API calls so it should be used with caution.
    """
    endpoint = request.endpoint or ""
    is_api = endpoint.split(".")[0] == "api"
    if is_api and not config["ckan.auth.enable_cookie_auth_in_api"]:
        return

    for p in PluginImplementations(IAuthenticator):
        if user := p.identify_user(user_id):
            return user

    # give API Token authentication higher precedence than default session
    # login
    if user := _get_user_for_apitoken():
        g.login_via_auth_header = True
        return user

    return model.User.get(user_id)


def load_user_from_request(
        request: Request
) -> model.User | model.AnonymousUser | None:
    """
    This callback function is called whenever a user could not be
    authenticated via the session cookie, so we fall back to the API token.
    """
    for p in PluginImplementations(IAuthenticator):
        if user := p.identify_user():
            return user

    # this flag is used to disable CSRF protection for users logged in via API
    # token and **for anonymous users**. The name may be misleading, but it
    # must be enabled even for anonymous user.
    g.login_via_auth_header = True

    # similar lines are executed when user loaded from session. There they are
    # used to override session information using header. Here they are used as
    # fallback, when session does not exist.
    if user := _get_user_for_apitoken():
        return user


def _get_user_for_apitoken() -> model.User | None:
    apitoken_header_name = config["apitoken_header_name"]
    apitoken: str = request.headers.get(apitoken_header_name, "")

    if not apitoken:
        return None
    apitoken = str(apitoken)
    user = api_token.get_user_from_token(apitoken)
    log.debug(
        'Received API Token: %s[...]. Identified user: %s',
        apitoken[:10],
        user.name if user else None,
    )

    return user


def get_locale() -> str:
    u'''
    Return the value of the `CKAN_LANG` key of the WSGI environ,
    set by the I18nMiddleware based on the URL.
    If no value is defined, it defaults to `ckan.locale_default` or `en`.
    '''
    return request.environ.get(
        u'CKAN_LANG',
        config.get(u'ckan.locale_default'))


def ckan_before_request() -> Optional[Response]:
    u'''
    Common handler executed before all Flask requests

    If a response is returned by any of the functions called (
    currently ``identify_user()` only) any further processing of the
    request will be stopped and that response will be returned.

    '''
    response = None

    g.__timer = time.time()

    # Update app_globals
    app_globals.app_globals._check_uptodate()

    # Identify the user from the flask-login cookie or the API header
    # Sets g.user and g.userobj for extensions
    response = identify_user()

    # Disable CSRF protection if user was logged in via the Authorization
    # header
    if g.get("login_via_auth_header"):
        # Get the actual view function, as it might not match the endpoint,
        # eg "organization.edit" -> "group.edit", or custom package types
        endpoint = request.endpoint or ""
        if endpoint not in {"user.login", "user.register"}:
            view = current_app.view_functions.get(endpoint)
            if view:
                csrf.exempt_this_request()

    # Set the csrf_field_name so we can use it in our templates
    g.csrf_field_name = config.get("WTF_CSRF_FIELD_NAME")

    # Provide g.controller and g.action for backward compatibility
    # with extensions
    set_controller_and_action()

    set_ckan_current_url(request.environ)

    return response


def ckan_after_request(response: Response) -> Response:
    u'''Common handler executed after all Flask requests'''

    # Dispose of the SQLALchemy session
    model.Session.remove()

    # Set CORS headers if necessary
    response = set_cors_headers_for_response(response)

    # Set Cache Control headers
    response = set_cache_control_headers_for_response(response)

    r_time = time.time() - g.__timer
    url = request.environ['PATH_INFO']
    status_code = response.status_code

    log.info(' %s %s render time %.3f seconds', status_code, url, r_time)

    return response


class CKAN_AppCtxGlobals(_AppCtxGlobals):  # noqa

    '''Custom Flask AppCtxGlobal class (flask.g).'''

    def __getattr__(self, name: str):
        '''
        If flask.g doesn't have attribute `name`, fall back to CKAN's
        app_globals object.
        If the key is also not found in there, an AttributeError will be raised
        '''
        return getattr(app_globals.app_globals, name)


class CKANFlask(MultiStaticFlask):

    '''Extend the Flask class with a special method called on incoming
     requests by AskAppDispatcherMiddleware.
    '''

    app_name: str = 'flask_app'
    static_folder: list[str]


def _register_plugins_blueprints(app: CKANApp):
    """ Register all blueprints defined in plugins by IBlueprint
    """
    for plugin in PluginImplementations(IBlueprint):
        plugin_blueprints = plugin.get_blueprint()
        if isinstance(plugin_blueprints, list):
            for blueprint in plugin_blueprints:
                app.register_blueprint(blueprint)
        else:
            app.register_blueprint(plugin_blueprints)


def _register_core_blueprints(app: CKANApp):
    u'''Register all blueprints defined in the `views` folder
    '''
    def is_blueprint(mm: Any):
        return isinstance(mm, Blueprint) and getattr(mm, 'auto_register', True)

    path = os.path.join(os.path.dirname(__file__), '..', '..', 'views')

    for loader, name, __ in pkgutil.iter_modules([path], 'ckan.views.'):
        # type_ignore_reason: incorrect external type declarations
        spec = loader.find_spec(name)   # type: ignore
        if spec is not None:
            module = importlib.util.module_from_spec(spec)  # type: ignore
            sys.modules[name] = module
            if spec.loader is not None:
                spec.loader.exec_module(module)
                for blueprint in inspect.getmembers(module, is_blueprint):
                    app.register_blueprint(blueprint[1])
                    log.debug(
                        'Registered core blueprint: %r', blueprint[0]
                    )


def _register_error_handler(app: CKANApp):
    u'''Register error handler'''

    def error_handler(e: Exception) -> tuple[str, int]:
        debug = config.get('debug')
        if isinstance(e, HTTPException):
            if debug:
                log.debug(e, exc_info=sys.exc_info)  # type: ignore
            else:
                log.info(e)

            show_login_redirect_link = current_user.is_anonymous and type(
                e
            ) in (Unauthorized, Forbidden)
            extra_vars = {
                u'code': e.code,
                u'content': e.description,
                u'name': e.name,
                u'show_login_redirect_link': show_login_redirect_link
            }
            return base.render(
                'error_document_template.html', extra_vars), e.code or 500

        log.error(e, exc_info=sys.exc_info)  # type: ignore
        extra_vars = {u'code': [500], u'content': u'Internal server error'}
        return base.render(u'error_document_template.html', extra_vars), 500

    for code in default_exceptions:
        app.register_error_handler(code, error_handler)
    if not app.debug and not app.testing:
        app.register_error_handler(Exception, error_handler)
        if config.get('email_to'):
            _setup_error_mail_handler(app)


def _setup_error_mail_handler(app: CKANApp):

    class ContextualFilter(logging.Filter):
        def filter(self, log_record: Any) -> bool:
            log_record.url = request.path
            log_record.method = request.method
            log_record.ip = request.environ.get("REMOTE_ADDR")
            log_record.headers = request.headers
            return True

    smtp_server = config.get('smtp.server')
    mailhost = cast("tuple[str, int]", tuple(smtp_server.split(':'))) \
        if ':' in smtp_server else smtp_server
    credentials = None
    if config.get('smtp.user'):
        credentials = (
            config.get('smtp.user'),
            config.get('smtp.password')
        )
    secure = () if config.get('smtp.starttls') else None
    mail_handler = SMTPHandler(
        mailhost=mailhost,
        fromaddr=config.get('error_email_from'),
        toaddrs=[config.get('email_to')],
        subject='Application Error',
        credentials=credentials,
        secure=secure
    )

    mail_handler.setLevel(logging.ERROR)
    mail_handler.setFormatter(logging.Formatter('''
Time:               %(asctime)s
URL:                %(url)s
Method:             %(method)s
IP:                 %(ip)s
Headers:            %(headers)s

'''))

    context_provider = ContextualFilter()
    app.logger.addFilter(context_provider)
    app.logger.addHandler(mail_handler)


def _setup_webassets(app: CKANApp):
    app.use_x_sendfile = config.get('ckan.webassets.use_x_sendfile')  # type: ignore

    webassets_folder = get_webassets_path()

    def webassets(path: str):
        return send_from_directory(webassets_folder, path)

    path = config["ckan.webassets.url"].rstrip("/")
    app.add_url_rule(f'{path}/<path:path>', 'webassets.index', webassets)
