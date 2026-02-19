# ========================
# IMPORTS
# ========================

# Standard library imports
import base64
import functools
import logging
import os
import re
import sys
import uuid
import warnings
from typing import Any, Optional
from urllib.parse import quote, urlparse, urlunparse

# Third-party imports
from celery.schedules import crontab
from flask import request, has_request_context, g
from flask_caching.backends.rediscache import RedisCache
from sqlalchemy import TypeDecorator

# Superset imports - only import config and utils that don't require app context
from superset.config import *
from superset.utils.encrypt import AbstractEncryptedFieldAdapter, EncryptedType

_encryption_logger = logging.getLogger(__name__)
# Configure logging for API request tracking
# Note: basicConfig only works if not already configured
if not logging.getLogger().handlers:
    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
    )

# Flask app initialization hook for request logging
def FLASK_APP_MUTATOR(app):
    """
    Mutator function to add request logging and URL fixing.
    
    CRITICAL: This function ensures:
    1. ProxyFix is configured correctly (via PROXY_FIX_CONFIG)
    2. Flask uses request domain instead of hardcoded domain (SERVER_NAME = None)
    3. Redirects preserve original request domain (fix_redirects_preserve_insights)
    """
    # Rate limiting is disabled (RATELIMIT_ENABLED = False)
    # This prevents NOSCRIPT errors with KVRocks which doesn't support Lua scripts
    limiter = getattr(app, 'limiter', None)
    if limiter and not getattr(app.config, 'RATELIMIT_ENABLED', True):
        logging.info("✅ Rate limiting is disabled (RATELIMIT_ENABLED = False)")
    
    # Note: Health endpoint exemption is not needed since rate limiting is disabled

    
    @app.before_request
    def exempt_health_from_rate_limiting():
        """Exempt health endpoints from rate limiting (if enabled)"""
        if getattr(app.config, 'RATELIMIT_ENABLED', False):
            path = request.path
            if path in ['/health', '/insights/health'] or path.endswith('/health'):
                request._rate_limit_exempt = True
    
    @app.before_request
    def log_incoming_requests():
        """Log all incoming API requests and check for /insights prefix"""
        
        path = request.path
        method = request.method
        
        # CRITICAL: Skip health checks immediately to avoid any overhead
        # Health checks are too frequent and don't need logging
        if path.endswith('/health') or path.endswith('/healthcheck') or path.endswith('/ping'):
            return None
        
        is_api_call = '/api/' in path
        
        # CRITICAL: Check for guest token in headers BEFORE any path rewriting
        # This ensures we can log it even if path rewriting happens
        guest_token_header = request.headers.get('X-GuestToken') or request.headers.get('x-guesttoken')
        guest_token_form = request.form.get('guest_token') if request.method == 'POST' else None
        guest_token_present = guest_token_header or guest_token_form
        
        # Special logging for /api/v1/me/roles/ endpoint to debug guest token issues
        if '/api/v1/me/roles/' in path or path.endswith('/me/roles/'):
            logging.debug(
                f"🔍 [ME/ROLES] {method} {path} - "
                f"Guest Token: {'present' if guest_token_header else 'MISSING'}"
            )
        
        if is_api_call:
            # Log chart/data API calls (simplified)
            if '/chart/data' in path:
                logging.debug(
                    f"📊 [Chart Data] {method} {path} - "
                    f"Guest Token: {'present' if guest_token_present else 'missing'}"
                )
            
            # Check if /insights prefix is present in the full URL or script_root
            # When APPLICATION_ROOT is set, request.path is relative to the root,
            # so we need to check request.script_root or the full URL
            full_url = request.url
            script_root = request.script_root or ''
            has_insights = '/insights' in full_url or script_root == '/insights'
            
            if not has_insights:
                # CRITICAL: Rewrite API paths missing /insights prefix internally (don't redirect)
                # This fixes exports from embedded dashboards that use /api/v1/chart/data directly
                # Safety check: Only rewrite if path starts with /api/ AND doesn't already have /insights
                # We rewrite internally instead of redirecting to preserve guest_token in form data
                if path.startswith('/api/') and '/insights' not in path:
                    new_path = f'/insights{path}'
                    
                    # Rewrite the request path internally - this preserves POST data and guest_token
                    # CRITICAL: Headers are preserved automatically, so X-GuestToken will still be available
                    request.environ['PATH_INFO'] = new_path
                    request.path = new_path
                    logging.debug(f"🔄 [PATH REWRITE] {path} → {new_path}")
                else:
                    # Log missing /insights prefix
                    logging.debug(f"❌ [MISSING PREFIX] {method} {path}")
    
    @app.after_request
    def fix_redirects_preserve_insights(response):
        """
        Ensure ALL redirects preserve /insights prefix AND original request domain.
        This prevents domain changes (e.g., test7.okjeeves.tech → insights.okjeeves.tech)
        """
        
        # CRITICAL: OPTIONS requests (CORS preflight) must NOT be modified
        # Browsers don't allow redirects on preflight requests
        if request.method == 'OPTIONS':
            return response
        
        # CRITICAL: Log authentication failures for /me/roles/ endpoint
        if request.path and ('/api/v1/me/roles/' in request.path or request.path.endswith('/me/roles/')):
            from flask import g
            guest_token_header = request.headers.get('X-GuestToken') or request.headers.get('x-guesttoken')
            guest_token_form = request.form.get('guest_token') if request.method == 'POST' else None
            
            if response.status_code == 401:
                logging.error(
                    f"❌ [ME/ROLES] 401 - "
                    f"Guest Token: {'present' if guest_token_header else 'MISSING'}"
                )
            else:
                logging.debug(f"✅ [ME/ROLES] {response.status_code}")
        
        # Log chart/data responses (simplified)
        if request.path and ('/api/v1/chart/data' in request.path or '/chart/data' in request.path):
            # Only log non-200 responses
            if response.status_code != 200:
                logging.warning(
                    f"📤 [Chart Response] {request.method} {request.path} - "
                    f"Status: {response.status_code}, "
                    f"Content-Type: {response.content_type or 'none'}"
            )
            
            # Log authentication failures
            if response.status_code == 401:
                guest_token_header = request.headers.get('X-GuestToken') or request.headers.get('x-guesttoken')
                guest_token_form = request.form.get('guest_token') if request.method == 'POST' else None
                logging.error(
                        f"❌ [AUTH FAILURE] 401 for chart data - "
                        f"Guest Token Header: {'present' if guest_token_header else 'MISSING'}, "
                        f"Guest Token Form: {'present' if guest_token_form else 'MISSING'}"
                )
        
        # CRITICAL: For CSV/Excel exports, ensure proper download headers
        # This forces download instead of opening in browser
        if request.path and ('/api/v1/chart/data' in request.path or '/chart/data' in request.path):
            if response.status_code == 200:
                content_type = response.content_type or ''
                # Check if this is an export by content type
                if 'text/csv' in content_type or \
                   'application/vnd.ms-excel' in content_type or \
                   'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet' in content_type:
                    # Ensure Content-Disposition is set to force download
                    if 'Content-Disposition' not in response.headers:
                        # Determine file extension from content type
                        if 'csv' in content_type:
                            ext = 'csv'
                        elif 'excel' in content_type or 'spreadsheet' in content_type:
                            ext = 'xlsx'
                        else:
                            ext = 'csv'
                        
                        filename = f"superset_export.{ext}"
                        response.headers['Content-Disposition'] = f'attachment; filename="{filename}"'
                        logging.info(f"📥 Added Content-Disposition for {ext.upper()} download")
                    
                    # Ensure CORS headers are present for downloads from embedded iframes
                    origin = request.headers.get('Origin')
                    if origin:
                        response.headers['Access-Control-Allow-Origin'] = origin
                        response.headers['Access-Control-Allow-Credentials'] = 'true'
                        response.headers['Access-Control-Expose-Headers'] = 'Content-Disposition'
                        logging.debug(f"📥 Added CORS headers for export from origin: {origin}")
        
        if response.status_code in [301, 302, 303, 307, 308]:
            location = response.headers.get("Location", "")
            original_location = location
            
            # Get original request domain to preserve it in redirects
            # Priority: X-Forwarded-Host > Host header > request.host
            original_host = (
                request.headers.get("X-Forwarded-Host") or 
                request.headers.get("Host") or 
                request.host or
                ""
            )
            original_scheme = (
                request.headers.get("X-Forwarded-Proto") or 
                request.headers.get("X-Forwarded-Scheme") or 
                request.scheme or 
                ("https" if request.is_secure else "http")
            )
            
            # Extract domain from host (remove port if present)
            original_domain = original_host.split(":")[0] if original_host else None
            
            # Get allowed domains from config (fallback to module-level variable if not in config)
            allowed_domains = app.config.get("SUPERSET_WEBSERVER_DOMAINS", None)
            if allowed_domains is None:
                # Fallback: try to get from module-level variable
                config_module = sys.modules.get(__name__)
                if config_module and hasattr(config_module, "SUPERSET_WEBSERVER_DOMAINS"):
                    allowed_domains = getattr(config_module, "SUPERSET_WEBSERVER_DOMAINS", set())
                else:
                    allowed_domains = set()
            
            # Fix double /static/static/ in redirect URLs FIRST (before other fixes)
            if "/static/static/" in location:
                location = location.replace("/static/static/", "/static/")
                response.headers["Location"] = location
                logging.debug(f"🔧 Fixed double static in redirect: {original_location} → {location}")

            if location.startswith("http://") or location.startswith("https://"):
                try:
                    parsed = urlparse(location)
                    redirect_domain = parsed.netloc.split(":")[0]  # Remove port if present
                    
                    # CRITICAL: Always fix the path to include /insights prefix if missing
                    fixed_path = parsed.path
                    if fixed_path.startswith("/") and not fixed_path.startswith("/insights"):
                        fixed_path = "/insights" + fixed_path
                        logging.info(f"🔧 Added /insights prefix to absolute URL: {location} → {fixed_path}")
                    
                    # Check if redirect domain is different from original domain
                    # and if it's one of the allowed domains (okjeeves.tech subdomain)
                    if redirect_domain != original_domain and original_domain:
                        # Check if both domains are under allowed domains (e.g., okjeeves.tech)
                        redirect_is_allowed = any(
                            redirect_domain.endswith(f".{domain}") or redirect_domain == domain 
                            for domain in allowed_domains
                        ) if allowed_domains else False
                        original_is_allowed = any(
                            original_domain.endswith(f".{domain}") or original_domain == domain 
                            for domain in allowed_domains
                        ) if allowed_domains else False
                        if allowed_domains and redirect_is_allowed and original_is_allowed:
                            # Reconstruct URL with original domain
                            new_netloc = original_domain
                            if ":" in parsed.netloc:
                                # Preserve port from redirect URL if present
                                port = parsed.netloc.split(":")[1]
                                new_netloc = f"{original_domain}:{port}"
                            new_scheme = original_scheme
                            
                            # Reconstruct the URL
                            location = urlunparse((
                                new_scheme,
                                new_netloc,
                                fixed_path,
                                parsed.params,
                                parsed.query,
                                parsed.fragment
                            ))
                            logging.warning(f"🔧 Fixed domain and path in redirect: {original_location} → {location}")
                        else:
                            # Domain didn't need fixing, but path did
                            if fixed_path != parsed.path:
                                location = urlunparse((
                                    parsed.scheme,
                                    parsed.netloc,
                                    fixed_path,
                                    parsed.params,
                                    parsed.query,
                                    parsed.fragment
                                ))
                                logging.info(f"🔧 Fixed path in absolute redirect: {original_location} → {location}")
                    else:
                        # Same domain, but fix path if needed
                        if fixed_path != parsed.path:
                            location = urlunparse((
                                parsed.scheme,
                                parsed.netloc,
                                fixed_path,
                                parsed.params,
                                parsed.query,
                                parsed.fragment
                            ))
                            logging.info(f"🔧 Fixed path in redirect: {original_location} → {location}")
                except Exception as e:
                    logging.warning(f"⚠️ Could not fix domain in redirect URL: {e}", exc_info=True)

            if "/https//" in location or "/http//" in location or "/https://" in location or "/http://" in location:
                logging.error(f"❌ [fix_redirects_preserve_insights] DETECTED MALFORMED Location header: {location}")
                logging.error(f"    Original request: {request.method} {request.path}")
                logging.error(f"    Request URL: {request.url}")
                logging.error(f"    Referer: {request.referrer}")
                # Extract the correct path from the malformed URL

                patterns = [
                    r'/https://[^/]+(/insights/[^?]*?)(?:\?|$)',
                    r'/http://[^/]+(/insights/[^?]*?)(?:\?|$)',
                    r'/https//[^/]+(/insights/[^?]*?)(?:\?|$)',
                    r'/http//[^/]+(/insights/[^?]*?)(?:\?|$)',
                ]
                fixed_path = None
                for pattern in patterns:
                    match = re.search(pattern, location)
                    if match:
                        fixed_path = match.group(1)
                        logging.error(f"    Extracted path: {fixed_path}")
                        break
                if fixed_path:
                    location = fixed_path
                    response.headers["Location"] = location
                    logging.error(f"Fixed malformed Location: {original_location} → {location}")
                else:
                    logging.error(f"Could not fix malformed Location header! {original_location} {location}")
            
            # Fix relative URLs that are missing /insights
            if location.startswith("/") and not location.startswith("/insights"):
                # Add /insights prefix
                location = "/insights" + location
                response.headers["Location"] = location
                logging.debug(f"🔧 Fixed redirect: {original_location} → {location}")
            
            # Fix double prefix
            if "/insights/insights/" in location:
                location = location.replace("/insights/insights/", "/insights/")
                response.headers["Location"] = location
                logging.debug(f"🔧 Fixed double prefix: {original_location} → {location}")
            
            # Update the Location header with the fixed URL
            response.headers["Location"] = location
            
            # Log the final URL at debug level (too verbose for INFO)
            logging.debug(f"📍 Redirect: {response.status_code} → {location}")
        
        # Fix static file URLs in HTML response content
        # This handles cases where Flask-AppBuilder generates static URLs incorrectly
        # CRITICAL: Skip if response is in direct passthrough mode (streaming responses)
        if response.content_type and 'text/html' in response.content_type and not response.direct_passthrough:
            try:
                content = response.get_data(as_text=True)
                original_content = content
                
                # Fix /static/insights/static/... → /insights/static/...
                # This happens when templates generate /insights/static/... but something adds /static/ at the beginning
                content = content.replace('/static/insights/static/', '/insights/static/')
                
                # Fix double /static/static/ in HTML content
                content = content.replace('/static/static/', '/static/')
                content = content.replace('/insights/static/static/', '/insights/static/')
                
                # Fix missing /insights prefix for static assets
                # Pattern: href="/static/... or src="/static/... (but not /insights/static/)
                # Fix href="/static/... that don't have /insights (but preserve /insights/static/)
                def fix_static_url(match):
                    attr = match.group(1)  # href or src
                    url = match.group(2)   # /static/...
                    # Only fix if it doesn't already have /insights
                    if not url.startswith('/insights'):
                        return f'{attr}="/insights{url}"'
                    return match.group(0)  # Keep as-is
                
                content = re.sub(
                    r'(href|src)=["\'](/static/[^"\']+)["\']',
                    fix_static_url,
                    content
                )
                
                if content != original_content:
                    response.set_data(content)
                    logging.warning(f"🔧 Fixed static URLs in HTML response (double static and missing /insights)")
            except Exception as e:
                # Don't fail if we can't fix the content
                logging.warning(f"⚠️  Could not fix HTML content: {e}", exc_info=True)
        
        return response
    
    # Override DatasetRestApi.get() to allow guest users to access dataset metadata
    # This is crucial for drill-to-detail functionality in embedded dashboards
    try:
        from superset.datasets.api import DatasetRestApi
        from superset.models.slice import Slice
        from superset.extensions import db
        from flask import g, current_app
        from superset.connectors.sqla.models import SqlaTable
        from superset.models.dashboard import Dashboard
        from superset.models.embedded_dashboard import EmbeddedDashboard
        from flask_appbuilder.const import API_RESULT_RES_KEY, API_SELECT_COLUMNS_RIS_KEY
        from superset.utils.core import parse_boolean_string
        from superset.jinja_context import get_template_processor
        from superset.exceptions import SupersetTemplateException
        
        # Store original method
        original_dataset_get = DatasetRestApi.get
        
        @functools.wraps(original_dataset_get)
        def dataset_get_with_guest_access(self, pk: int, **kwargs):
            """
            Override DatasetRestApi.get() to allow guest users to access dataset metadata
            if the dataset is used in any chart accessible to the guest user.
            """
            from superset import security_manager
            from flask import request as flask_request
            
            # Check if user is a guest user
            is_guest = hasattr(g, 'user') and g.user and hasattr(g.user, 'is_guest_user') and g.user.is_guest_user
            logging.info(f"🚀 [DatasetRestApi.get] OVERRIDE CALLED for dataset_id={pk}, is_guest={is_guest}")
            
            # For regular users, use original method
            if not is_guest:
                logging.info(f"👤 [DatasetRestApi.get] Regular user, using original method for dataset {pk}")
                return original_dataset_get(self, pk, **kwargs)
            
            # For guest users, check if dataset is accessible
            guest_token_resources = getattr(g.user, 'resources', [])
            logging.info(f"📋 [DatasetRestApi.get] Guest token resources: {len(guest_token_resources)} resources")
            
            # Find all accessible chart IDs
            accessible_chart_ids = []
            for resource in guest_token_resources:
                if resource.get('type') == 'chart':
                    accessible_chart_ids.append(resource.get('id'))
                elif resource.get('type') == 'dashboard':
                    dashboard_id = resource.get('id')
                    dashboard_uuid = None
                    if isinstance(dashboard_id, str):
                        try:
                            dashboard_uuid = uuid.UUID(dashboard_id)
                        except (ValueError, TypeError):
                            pass
                    
                    dashboard = None
                    if dashboard_uuid:
                        embedded_dashboard = db.session.query(EmbeddedDashboard).filter(
                            EmbeddedDashboard.uuid == dashboard_uuid
                        ).first()
                        if embedded_dashboard:
                            dashboard = embedded_dashboard.dashboard
                    
                    if not dashboard and dashboard_id:
                        dashboard = db.session.query(Dashboard).filter(Dashboard.id == dashboard_id).first()
                    
                    if dashboard:
                        charts = dashboard.slices or []
                        accessible_chart_ids.extend([str(chart.id) for chart in charts])
                        logging.info(f"📊 [DatasetRestApi.get] Found {len(charts)} charts in dashboard {dashboard_id}")
            
            # Check if dataset is used in any accessible chart
            if not accessible_chart_ids:
                logging.warning(f"⚠️ [DatasetRestApi.get] No accessible charts for guest user")
                return self.response_404()
            
            chart_id_ints = [int(cid) for cid in accessible_chart_ids if str(cid).isdigit()]
            if not chart_id_ints:
                logging.warning(f"⚠️ [DatasetRestApi.get] No valid chart IDs")
                return self.response_404()
            
            dataset_used = db.session.query(Slice).filter(
                Slice.datasource_id == pk,
                Slice.id.in_(chart_id_ints)
            ).first()
            
            if not dataset_used:
                logging.warning(f"⚠️ [DatasetRestApi.get] Dataset {pk} not used in accessible charts")
                return self.response_404()
            
            logging.info(f"✅ [DatasetRestApi.get] Dataset {pk} accessible via chart {dataset_used.id}")
            
            # Query dataset and build response
            dataset = db.session.query(SqlaTable).filter(SqlaTable.id == pk).first()
            if not dataset:
                logging.error(f"❌ [DatasetRestApi.get] Dataset {pk} not found in database")
                return self.response_404()
            
            # Build response
            response: dict[str, Any] = {}
            args = kwargs.get("rison", {})
            select_cols = args.get(API_SELECT_COLUMNS_RIS_KEY, [])
            pruned_select_cols = [col for col in select_cols if col in self.show_columns]
            
            self.set_response_key_mappings(
                response,
                self.get,
                args,
                **{API_SELECT_COLUMNS_RIS_KEY: pruned_select_cols},
            )
            
            if pruned_select_cols:
                show_model_schema = self.model2schemaconverter.convert(pruned_select_cols)
            else:
                show_model_schema = self.show_model_schema
            
            response["id"] = pk
            response[API_RESULT_RES_KEY] = show_model_schema.dump(dataset, many=False)
            
            # Handle rendered SQL if requested
            if parse_boolean_string(flask_request.args.get("include_rendered_sql")):
                try:
                    processor = get_template_processor(database=dataset.database)
                    response["result"] = DatasetRestApi.render_dataset_fields(
                        response["result"], processor
                    )
                except SupersetTemplateException as ex:
                    return self.response_400(message=str(ex))
            
            logging.info(f"✅ [DatasetRestApi.get] Successfully built response for dataset {pk}")
            return self.response(200, **response)
        
        
        # CRITICAL: In Superset 5, we need to properly replace the method
        # The @protect() decorator runs BEFORE the method, so we need to ensure our logic runs
        # Replace the method while preserving decorators
        DatasetRestApi.get = dataset_get_with_guest_access
        
        # Copy all metadata from original method to preserve Flask-AppBuilder decorators
        dataset_get_with_guest_access.__dict__.update(original_dataset_get.__dict__)
        if hasattr(original_dataset_get, '__wrapped__'):
            dataset_get_with_guest_access.__wrapped__ = original_dataset_get.__wrapped__
        if hasattr(original_dataset_get, '__name__'):
            dataset_get_with_guest_access.__name__ = original_dataset_get.__name__
        if hasattr(original_dataset_get, '__qualname__'):
            dataset_get_with_guest_access.__qualname__ = original_dataset_get.__qualname__
        if hasattr(original_dataset_get, '__module__'):
            dataset_get_with_guest_access.__module__ = original_dataset_get.__module__
        
        # Also override the class method directly
        setattr(DatasetRestApi, 'get', dataset_get_with_guest_access)
        
        logging.info("✅ Overrode DatasetRestApi.get() to allow guest users to access dataset metadata")
    except Exception as e:
        logging.error(f"❌ Failed to override DatasetRestApi.get(): {e}", exc_info=True)
        # Don't fail app startup if override fails
    
    # CRITICAL: Override DatasetRestApi.has_access to bypass @protect() permission check for guest users
    # The @protect() decorator calls has_access() before the method runs, so we need to override it
    try:
        from superset.datasets.api import DatasetRestApi
        from flask import g
        from superset.extensions import db
        from superset.models.slice import Slice
        from superset.models.dashboard import Dashboard
        from superset.models.embedded_dashboard import EmbeddedDashboard
        
        # Store original has_access method - it's inherited from base class, so get it from MRO
        # has_access is defined in Flask-AppBuilder's BaseApi or ModelRestApi
        original_has_access = None
        for base_class in DatasetRestApi.__mro__:
            if hasattr(base_class, 'has_access'):
                original_has_access = base_class.has_access
                break
        
        if not original_has_access:
            # Fallback: try to get it directly (might be a descriptor)
            original_has_access = getattr(DatasetRestApi, 'has_access', None)
        
        if not original_has_access:
            # has_access might not exist - @protect() might use security_manager.can_access() instead
            # In that case, we rely on the permissions we're adding to Gamma role
            logging.debug("⚠️  Could not find has_access method to override - this is normal in some Superset versions")
            logging.debug("   Note: @protect() may use security_manager.can_access() which we've already overridden")
        else:
            # Define the override function inside the else block
            @functools.wraps(original_has_access)
            def has_access_with_guest_bypass(self, permission_name: str | None = None, **kwargs) -> bool:
                """
                Override has_access to allow guest users to access dataset metadata
                if the dataset is used in any chart accessible to the guest user.
                """
                # Check if user is a guest user
                is_guest = (
                    hasattr(g, 'user') and 
                    g.user and 
                    hasattr(g.user, 'is_guest_user') and 
                    g.user.is_guest_user
                )
                
                # For guest users accessing dataset "show" permission, check if dataset is accessible
                if is_guest and permission_name == "show" and self.class_permission_name == "Dataset":
                    # Get dataset ID from request path
                    # Extract dataset ID from URL path like /api/v1/dataset/125
                    path_match = re.search(r'/dataset/(\d+)', request.path)
                    if path_match:
                        dataset_id = int(path_match.group(1))
                        logging.info(f"🔍 [DatasetRestApi.has_access] Guest user checking access to dataset {dataset_id}")
                        
                        # Check if dataset is used in any accessible chart
                        guest_token_resources = getattr(g.user, 'resources', [])
                        
                        # Find accessible chart IDs
                        accessible_chart_ids = []
                        for resource in guest_token_resources:
                            if resource.get('type') == 'chart':
                                accessible_chart_ids.append(str(resource.get('id', '')))
                            elif resource.get('type') == 'dashboard':
                                dashboard_id = resource.get('id')
                                dashboard = None
                                
                                # Try UUID first
                                if isinstance(dashboard_id, str):
                                    try:
                                        dashboard_uuid = uuid.UUID(dashboard_id)
                                        embedded_dashboard = db.session.query(EmbeddedDashboard).filter(
                                            EmbeddedDashboard.uuid == dashboard_uuid
                                        ).first()
                                        if embedded_dashboard:
                                            dashboard = embedded_dashboard.dashboard
                                    except (ValueError, TypeError):
                                        pass
                                
                                # Fallback to ID
                                if not dashboard:
                                    dashboard = db.session.query(Dashboard).filter(Dashboard.id == dashboard_id).first()
                                
                                if dashboard:
                                    charts = dashboard.slices or []
                                    accessible_chart_ids.extend([str(chart.id) for chart in charts])
                        
                        # Check if dataset is used in any accessible chart
                        if accessible_chart_ids:
                            chart_id_ints = [int(cid) for cid in accessible_chart_ids if cid.isdigit()]
                            if chart_id_ints:
                                dataset_used = db.session.query(Slice).filter(
                                    Slice.datasource_id == dataset_id,
                                    Slice.id.in_(chart_id_ints)
                                ).first()
                                
                                if dataset_used:
                                    logging.info(f"✅ [DatasetRestApi.has_access] Granting access to dataset {dataset_id} for guest user (used in chart {dataset_used.id})")
                                    return True
                        
                        logging.warning(f"⚠️  [DatasetRestApi.has_access] Denying access to dataset {dataset_id} for guest user (no matching charts)")
                        return False
                
                # For non-guest users or other permissions, use original method
                return original_has_access(self, permission_name, **kwargs)
            
            # Replace the method only if we found the original and defined the override
            # This assignment is inside the else block, so has_access_with_guest_bypass is guaranteed to exist
            DatasetRestApi.has_access = has_access_with_guest_bypass
            logging.info("✅ Overrode DatasetRestApi.has_access() to bypass @protect() permission check for guest users")
        # If original_has_access was not found, we skip the override (already logged warning above)
    except Exception as e:
        logging.error(f"❌ Failed to override DatasetRestApi.has_access(): {e}", exc_info=True)
        # Don't fail app startup if override fails
    
    # CRITICAL: Override security_manager.raise_for_access to allow guest users to access charts/datasources
    # Guest users should be able to access resources specified in their guest token
    try:
        from superset import security_manager
        from flask import g
        from superset.extensions import db
        from superset.models.slice import Slice
        from superset.models.dashboard import Dashboard
        from superset.models.embedded_dashboard import EmbeddedDashboard
        
        # Store original method
        original_raise_for_access = security_manager.raise_for_access
        
        @functools.wraps(original_raise_for_access)
        def raise_for_access_with_guest_bypass(
            self,
            dashboard=None,
            chart=None,
            database=None,
            datasource=None,
            query=None,
            query_context=None,
            table=None,
            viz=None,
            sql=None,
            catalog=None,
            schema=None,
            template_params=None,
        ):
            """
            Override raise_for_access to bypass permission checks for guest users.
            Guest users can access charts/datasources if they're in their guest token resources.
            """
            # Check if user is a guest user
            is_guest = (
                hasattr(g, 'user') and 
                g.user and 
                hasattr(g.user, 'is_guest_user') and 
                g.user.is_guest_user
            )
            
            if is_guest:
                # For guest users, check if they have access via guest token resources
                guest_token_resources = getattr(g.user, 'resources', [])
                
                # Check dashboard access (handled by original method's has_guest_access)
                if dashboard:
                   # so don't pass 'self' again - just pass keyword arguments
                    return original_raise_for_access(
                        dashboard=dashboard,
                        chart=chart,
                        database=database,
                        datasource=datasource,
                        query=query,
                        query_context=query_context,
                        table=table,
                        viz=viz,
                        sql=sql,
                        catalog=catalog,
                        schema=schema,
                        template_params=template_params,
                    )
                
                # For charts, check if chart is in guest token resources
                if chart:
                    chart_id = str(chart.id) if hasattr(chart, 'id') else None
                    chart_uuid = getattr(chart, 'uuid', None)
                    
                    # Check if chart is directly in resources
                    for resource in guest_token_resources:
                        if resource.get('type') == 'chart':
                            resource_id = str(resource.get('id', ''))
                            if resource_id == chart_id or resource_id == chart_uuid:
                                # Guest user has access to this chart - bypass permission check
                                return
                    
                    # Check if chart is in a dashboard that guest has access to
                    if hasattr(chart, 'dashboards') and chart.dashboards:
                        for dashboard_obj in chart.dashboards:
                            dashboard_id = str(dashboard_obj.id)
                            dashboard_uuid = getattr(dashboard_obj, 'uuid', None)
                            
                            for resource in guest_token_resources:
                                if resource.get('type') == 'dashboard':
                                    resource_id = str(resource.get('id', ''))
                                    if resource_id == dashboard_id or resource_id == dashboard_uuid:
                                        # Guest user has access to dashboard containing this chart
                                        return
                    
                    # Chart not accessible - let original method raise exception
                    # CRITICAL: original_raise_for_access is already bound to security_manager,
                    # so don't pass 'self' again - just pass keyword arguments
                    return original_raise_for_access(
                        dashboard=dashboard,
                        chart=chart,
                        database=database,
                        datasource=datasource,
                        query=query,
                        query_context=query_context,
                        table=table,
                        viz=viz,
                        sql=sql,
                        catalog=catalog,
                        schema=schema,
                        template_params=template_params,
                    )
                
                # For datasources/datasets, check if they're used in accessible charts
                # CRITICAL: This handles both datasource and dataset access for guest users
                if datasource:
                    datasource_id = str(datasource.id) if hasattr(datasource, 'id') else None
                    
                    # Get all accessible chart IDs from guest token
                    accessible_chart_ids = []
                    for resource in guest_token_resources:
                        if resource.get('type') == 'chart':
                            accessible_chart_ids.append(str(resource.get('id', '')))
                        elif resource.get('type') == 'dashboard':
                            dashboard_id = resource.get('id')
                            dashboard = None
                            
                            # Try UUID first
                            if isinstance(dashboard_id, str):
                                try:
                                    dashboard_uuid = uuid.UUID(dashboard_id)
                                    embedded_dashboard = db.session.query(EmbeddedDashboard).filter(
                                        EmbeddedDashboard.uuid == dashboard_uuid
                                    ).first()
                                    if embedded_dashboard:
                                        dashboard = embedded_dashboard.dashboard
                                except (ValueError, TypeError):
                                    pass
                            
                            # Fallback to ID
                            if not dashboard:
                                dashboard = db.session.query(Dashboard).filter(Dashboard.id == dashboard_id).first()
                            
                            if dashboard:
                                charts = dashboard.slices or []
                                accessible_chart_ids.extend([str(chart.id) for chart in charts])
                    
                    if accessible_chart_ids and datasource_id:
                        chart_id_ints = [int(cid) for cid in accessible_chart_ids if cid.isdigit()]
                        if chart_id_ints and datasource_id.isdigit():
                            chart_using_datasource = db.session.query(Slice).filter(
                                Slice.datasource_id == int(datasource_id),
                                Slice.id.in_(chart_id_ints)
                            ).first()
                            
                            if chart_using_datasource:
                                # Datasource is used in an accessible chart - allow access
                                return
                    
                    # Datasource not accessible - let original method raise exception
                    # CRITICAL: original_raise_for_access is already bound to security_manager,
                    # so don't pass 'self' again - just pass keyword arguments
                    return original_raise_for_access(
                        dashboard=dashboard,
                        chart=chart,
                        database=database,
                        datasource=datasource,
                        query=query,
                        query_context=query_context,
                        table=table,
                        viz=viz,
                        sql=sql,
                        catalog=catalog,
                        schema=schema,
                        template_params=template_params,
                    )
                
                # For query_context, check if it's for an accessible chart/datasource
                if query_context:
                    # Extract chart/datasource from query_context and check access
                    qc_datasource = getattr(query_context, '_qc_datasource', None)
                    if qc_datasource:
                        # Check datasource access (same logic as above)
                        datasource_id = str(qc_datasource.id) if hasattr(qc_datasource, 'id') else None
                        
                        accessible_chart_ids = []
                        for resource in guest_token_resources:
                            if resource.get('type') == 'chart':
                                accessible_chart_ids.append(str(resource.get('id', '')))
                            elif resource.get('type') == 'dashboard':
                                dashboard_id = resource.get('id')
                                if dashboard_id and str(dashboard_id).isdigit():
                                    charts = db.session.query(Slice).join(
                                        Slice.dashboards
                                    ).filter(
                                        Slice.dashboards.any(id=int(dashboard_id))
                                    ).all()
                                    accessible_chart_ids.extend([str(chart.id) for chart in charts])
                        
                        if accessible_chart_ids and datasource_id and datasource_id.isdigit():
                            chart_id_ints = [int(cid) for cid in accessible_chart_ids if cid.isdigit()]
                            if chart_id_ints:
                                chart_using_datasource = db.session.query(Slice).filter(
                                    Slice.datasource_id == int(datasource_id),
                                    Slice.id.in_(chart_id_ints)
                                ).first()
                                
                                if chart_using_datasource:
                                    # Query context is for an accessible chart - allow access
                                    return
                    
                    # Query context not accessible - let original method raise exception
                    return original_raise_for_access(
                        dashboard=dashboard,
                        chart=chart,
                        database=database,
                        datasource=datasource,
                        query=query,
                        query_context=query_context,
                        table=table,
                        viz=viz,
                        sql=sql,
                        catalog=catalog,
                        schema=schema,
                        template_params=template_params,
                    )
            
            # Not a guest user or no special handling needed - use original method
            return original_raise_for_access(
                dashboard=dashboard,
                chart=chart,
                database=database,
                datasource=datasource,
                query=query,
                query_context=query_context,
                table=table,
                viz=viz,
                sql=sql,
                catalog=catalog,
                schema=schema,
                template_params=template_params,
            )
        
        # Replace the method
        security_manager.raise_for_access = raise_for_access_with_guest_bypass.__get__(security_manager, security_manager.__class__)
        logging.info("✅ Overrode security_manager.raise_for_access() to allow guest users to access charts/datasources from guest token")
    except Exception as e:
        logging.error(f"❌ Failed to override security_manager.raise_for_access(): {e}", exc_info=True)
        # Don't fail app startup if override fails
    
    # CRITICAL: Override SecurityRestApi.guest_token() to pass role_name from request
    # This allows the REST API endpoint to accept and use role_name
    try:
        from superset.security.api import SecurityRestApi
        from flask import request as flask_request
        
        # Store original method
        original_guest_token_endpoint = SecurityRestApi.guest_token
        
        @functools.wraps(original_guest_token_endpoint)
        def guest_token_with_role_support(self):
            """Override guest_token endpoint to support role_name in request body."""
            from superset.security.api import guest_token_create_schema
            from superset.exceptions import SupersetGenericErrorException
            from superset.commands.dashboard.embedded.exceptions import EmbeddedDashboardNotFoundError
            from marshmallow import ValidationError
            from flask import current_app
            
            try:
                # CRITICAL: Get role_name from raw request BEFORE schema validation
                # The schema doesn't include role_name field, so it gets stripped during load()
                raw_request_data = flask_request.json or {}
                role_name = raw_request_data.get("role_name")  # Get BEFORE schema validation
                
                logging.info(f"🔍 REST API: Raw request has role_name='{role_name}'")
                
                # Now validate with schema (this will strip role_name but we already have it)
                body = guest_token_create_schema.load(raw_request_data)
                
                self.appbuilder.sm.validate_guest_token_resources(body["resources"])
                guest_token_validator_hook = current_app.config.get("GUEST_TOKEN_VALIDATOR_HOOK")
                
                if guest_token_validator_hook is not None:
                    if callable(guest_token_validator_hook):
                        if not guest_token_validator_hook(body):
                            raise ValidationError(message="Guest token validation failed")
                    else:
                        raise SupersetGenericErrorException(message="Guest token validator hook not callable")
                
                if role_name:
                    logging.info(f"🔑 REST API: Creating guest token with role_name='{role_name}'")
                    token = self.appbuilder.sm.create_guest_access_token(
                        body["user"], body["resources"], body["rls"],
                        role_name=role_name  # ← Pass role_name!
                    )
                else:
                    logging.info(f"🔑 REST API: Creating guest token with default role (no role_name in request)")
                    token = self.appbuilder.sm.create_guest_access_token(
                        body["user"], body["resources"], body["rls"]
                    )
                
                return self.response(200, token=token)
            except EmbeddedDashboardNotFoundError as error:
                return self.response_400(message=error.message)
            except ValidationError as error:
                return self.response_400(message=error.messages)
        
        # Replace the method
        SecurityRestApi.guest_token = guest_token_with_role_support
        logging.info("✅ Overrode SecurityRestApi.guest_token() to support role_name in request body")
    except Exception as e:
        logging.error(f"❌ Failed to override SecurityRestApi.guest_token(): {e}", exc_info=True)
    
    # CRITICAL: Override create_guest_access_token to support role_name in JWT
    # This allows tokens to specify which role to use (Public, Gamma, etc.)
    try:
        from superset import security_manager
        
        # Store original method - CRITICAL: Get unbound method from class, not instance
        # This ensures we can call it properly if needed
        original_create_guest_access_token = security_manager.create_guest_access_token
        original_class_method = getattr(security_manager.__class__, 'create_guest_access_token', None)
        
        @functools.wraps(original_create_guest_access_token)
        def create_guest_access_token_with_role(self, user, resources, rls, role_name=None):
            """
            Override create_guest_access_token to include role_name in JWT.
            
            Args:
                role_name: Optional role name to use for this guest token (e.g., "Public", "Gamma")
                          If not provided, will use GUEST_ROLE_NAME from config
            """
            from flask import current_app
            
            secret = current_app.config["GUEST_TOKEN_JWT_SECRET"]
            algo = current_app.config["GUEST_TOKEN_JWT_ALGO"]
            exp_seconds = current_app.config["GUEST_TOKEN_JWT_EXP_SECONDS"]
            audience = self._get_guest_token_jwt_audience()
            
            # CRITICAL: Log secret details for debugging
            # Check if secret might need base64 decoding (for compatibility with token creation service)
            secret_preview = (secret[:10] + "...") if secret and len(str(secret)) > 10 else str(secret)[:10]
            secret_length = len(str(secret)) if secret else 0
            logging.info(
                f"🔑 [TOKEN CREATE] Creating guest token:\n"
                f"   Secret preview: '{secret_preview}'\n"
                f"   Secret length: {secret_length} chars\n"
                f"   Algorithm: '{algo}'\n"
                f"   Audience: '{audience}'\n"
                f"   Role name: '{role_name or '(default)'}'"
            )
            
            # CRITICAL: Use same method as original for time calculation (allows test mocking)
            # Note: _get_current_epoch_time is a static method, but can be called via self
            now = self._get_current_epoch_time()
            exp = now + exp_seconds
            
            # Build JWT claims - match original exactly, then add role_name if provided
            claims = {
                "user": user,
                "resources": resources,
                "rls_rules": rls,
                # Standard JWT claims (matching original):
                "iat": now,  # issued at
                "exp": exp,  # expiration time
                "aud": audience,
                "type": "guest",
            }
            
            # CRITICAL: Add role_name to JWT if provided (this is our custom addition)
            if role_name:
                claims["role_name"] = role_name
                # logging.info(f"🔑 Creating guest token with role_name='{role_name}'")
            else:
                # logging.debug(f"🔑 Creating guest token with default role (no role_name in JWT)")
                pass
            # CRITICAL: Use exact same encoding method as original
            # Ensure we're using the same pyjwt_for_guest_token instance
            token_bytes = self.pyjwt_for_guest_token.encode(claims, secret, algorithm=algo)
            # logging.info(f"🔑 Token created successfully (length: {len(token_bytes)} bytes, secret_length: {secret_length})")
            return token_bytes
        
        # Replace the method
        security_manager.create_guest_access_token = create_guest_access_token_with_role.__get__(security_manager, security_manager.__class__)
        logging.info("✅ Overrode create_guest_access_token() to support role_name in JWT")
    except Exception as e:
        logging.error(f"❌ Failed to override create_guest_access_token(): {e}", exc_info=True)
    
    # CRITICAL: Override parse_jwt_guest_token to add logging for debugging signature verification failures
    try:
        from superset import security_manager
        from flask import current_app
        
        # Store original method
        original_parse_jwt_guest_token = security_manager.parse_jwt_guest_token
        
        @functools.wraps(original_parse_jwt_guest_token)
        def parse_jwt_guest_token_with_logging(self, raw_token: str) -> dict:
            """
            Override parse_jwt_guest_token to add logging for debugging signature verification failures.
            This helps diagnose secret/audience mismatches.
            """
            secret = current_app.config["GUEST_TOKEN_JWT_SECRET"]
            algo = current_app.config["GUEST_TOKEN_JWT_ALGO"]
            audience = self._get_guest_token_jwt_audience()
            
            # Log secret and audience for debugging (only first few chars of secret for security)
            secret_preview = (secret[:10] + "...") if secret and len(str(secret)) > 10 else str(secret)[:10]
            logging.info(
                f"🔍 [TOKEN VERIFY] Attempting to verify guest token:\n"
                f"   Secret preview: '{secret_preview}'\n"
                f"   Algorithm: '{algo}'\n"
                f"   Expected audience: '{audience}'\n"
                f"   Token length: {len(raw_token)} chars"
            )
            
            try:
                decoded = self.pyjwt_for_guest_token.decode(
                    raw_token, secret, algorithms=[algo], audience=audience
                )
                # Extract audience from token for comparison
                token_audience = decoded.get("aud", "N/A")
                # logging.info(
                #     f"✅ [TOKEN VERIFY] Token verified successfully:\n"
                #     f"   Token audience: '{token_audience}'\n"
                #     f"   Expected audience: '{audience}'\n"
                #     f"   Match: {token_audience == audience}"
                # )
                return decoded
            except Exception as e:
                # Try to decode without audience verification to see if it's an audience issue
                try:
                    decoded_no_aud = self.pyjwt_for_guest_token.decode(
                        raw_token, secret, algorithms=[algo], options={"verify_aud": False}
                    )
                    token_audience = decoded_no_aud.get("aud", "N/A")
                    logging.error(
                        f"❌ [TOKEN VERIFY] Signature verification failed, but token decodes without audience check:\n"
                        f"   Error: {type(e).__name__}: {str(e)}\n"
                        f"   Token audience: '{token_audience}'\n"
                        f"   Expected audience: '{audience}'\n"
                        f"   This suggests an AUDIENCE mismatch, not a secret mismatch!"
                    )
                except Exception as e2:
                    logging.error(
                        f"❌ [TOKEN VERIFY] Signature verification failed even without audience check:\n"
                        f"   Original error: {type(e).__name__}: {str(e)}\n"
                        f"   No-audience error: {type(e2).__name__}: {str(e2)}\n"
                        f"   Secret preview: '{secret_preview}'\n"
                        f"   This suggests a SECRET mismatch - token was created with a different secret!"
                    )
                # Re-raise the original exception
                raise
        
        # Mark function as our custom override (for verification)
        parse_jwt_guest_token_with_logging._is_custom_override = True
        
        # CRITICAL: Override on the CLASS, not just the instance
        # This ensures the override persists even if Flask-AppBuilder creates new instances
        security_manager_class = security_manager.__class__
        original_class_method = getattr(security_manager_class, 'parse_jwt_guest_token', None)
        
        # Replace the method on the class
        security_manager_class.parse_jwt_guest_token = parse_jwt_guest_token_with_logging
        logging.info("✅ Overrode parse_jwt_guest_token() on class to add debugging logging")
        
        # Also override on the instance for immediate effect
        security_manager.parse_jwt_guest_token = parse_jwt_guest_token_with_logging.__get__(security_manager, security_manager_class)
        
        # Verify override was applied - check for our custom marker attribute
        try:
            # Check if the class method has our custom attribute
            class_method = security_manager_class.parse_jwt_guest_token
            if hasattr(class_method, '_is_custom_override'):
                logging.info("✅ Verified: parse_jwt_guest_token override is active on class")
            else:
                logging.warning(f"⚠️  parse_jwt_guest_token override may not be active on class")
            
            # Also check instance
            bound_method = security_manager.parse_jwt_guest_token
            func = bound_method.__func__ if hasattr(bound_method, '__func__') else bound_method
            if hasattr(func, '_is_custom_override'):
                logging.info("✅ Verified: parse_jwt_guest_token override is active on instance")
        except Exception as e:
            logging.warning(f"⚠️  Could not verify parse_jwt_guest_token override: {e}")
    except Exception as e:
        logging.error(f"❌ Failed to override parse_jwt_guest_token(): {e}", exc_info=True)
    
    # CRITICAL: Override get_guest_user_from_request to add logging before token parsing
    # This helps us see if the override is being called and what's happening
    try:
        from superset import security_manager
        from flask import current_app
        
        # Get the unbound method from the class (not the bound method from the instance)
        security_manager_class = security_manager.__class__
        original_get_guest_user_from_request = security_manager_class.get_guest_user_from_request
        
        def get_guest_user_from_request_with_logging(self, req):
            """
            Override get_guest_user_from_request to add logging before token parsing.
            This helps diagnose why parse_jwt_guest_token override isn't being called.
            """
            from flask import current_app
            
            # Get token from header or form (same logic as original)
            header_name = current_app.config.get("GUEST_TOKEN_HEADER_NAME", "X-GuestToken")
            raw_token = req.headers.get(header_name) or req.form.get("guest_token")
            
            if raw_token:
                # logging.info(
                #     f"🔍 [GUEST REQUEST] get_guest_user_from_request called:\n"
                #     f"   Header name: '{header_name}'\n"
                #     f"   Token preview: {raw_token[:50]}..."
                # )
                pass
            else:
                # No token found - return None early (same as original behavior)
                # logging.debug(f"🔍 [GUEST REQUEST] get_guest_user_from_request called but no token found")
                return None
            
            # Call original unbound method with self (which will call parse_jwt_guest_token)
            # This matches the original behavior exactly
            try:
                result = original_get_guest_user_from_request(self, req)
                # if result:
                #     logging.debug(f"✅ [GUEST REQUEST] Guest user created successfully")
                return result
            except Exception as e:
                logging.error(
                    f"❌ [GUEST REQUEST] get_guest_user_from_request failed:\n"
                    f"   Error: {type(e).__name__}: {str(e)}\n"
                    f"   Token preview: {raw_token[:50] if raw_token else 'N/A'}...\n"
                    f"   This error occurred during token parsing"
                )
                # Re-raise to let Flask-Login handle it (it will return 401)
                raise
        
        # Use functools.wraps to preserve method signature and metadata
        get_guest_user_from_request_with_logging = functools.wraps(original_get_guest_user_from_request)(get_guest_user_from_request_with_logging)
        
        # Override on class only - instances will automatically use this
        # Flask-Login's request_loader calls self.get_guest_user_from_request(request),
        # which will use the class method automatically
        security_manager_class.get_guest_user_from_request = get_guest_user_from_request_with_logging
        logging.info("✅ Overrode get_guest_user_from_request() to add logging")
    except Exception as e:
        logging.error(f"❌ Failed to override get_guest_user_from_request(): {e}", exc_info=True)
    
    # CRITICAL: Override get_guest_user_from_token to support dynamic role assignment
    # Guest tokens can now specify their own role, or fallback to Gamma
    try:
        from superset import security_manager
        from superset.security.guest_token import GuestToken, GuestUser
        from flask import current_app
        
        # Store original method
        original_get_guest_user_from_token = security_manager.get_guest_user_from_token
        
        @functools.wraps(original_get_guest_user_from_token)
        def get_guest_user_from_token_with_dynamic_role(self, token: GuestToken) -> GuestUser:
            """
            Override get_guest_user_from_token to support dynamic role assignment.
            
            Role selection priority:
            1. token.get("role_name") - if specified in the guest token (custom field)
            2. GUEST_ROLE_NAME config - from app config
            3. "Gamma" - default fallback
            
            This allows different guest tokens to have different roles (Public, Gamma, custom).
            """
            # CRITICAL: Access token as dict to read custom role_name field
            # GuestToken TypedDict doesn't define role_name, but JWT can contain extra fields
            token_dict = dict(token) if isinstance(token, dict) else {}
            token_role_name = token_dict.get("role_name")  # Custom field, not in TypedDict
            
            # Priority: token role > config role > Gamma default
            if token_role_name:
                guest_role_name = str(token_role_name)  # Ensure it's a string
            else:
                guest_role_name = current_app.config.get("GUEST_ROLE_NAME", "Gamma")
                # logging.debug(f"🔑 Using default role from config: '{guest_role_name}'")
            
            # Find the role in database
            guest_role = self.find_role(guest_role_name)
            
            # CRITICAL: If role not found, try to find Gamma as fallback
            if not guest_role:
                logging.warning(f"⚠️  Role '{guest_role_name}' not found in database, trying Gamma...")
                guest_role = self.find_role("Gamma")
            
            # If still not found, log error but continue (will use empty roles list)
            if not guest_role:
                logging.error(f"❌ Neither '{guest_role_name}' nor 'Gamma' role found in database!")
                logging.error("   Guest users will not have proper permissions. Run 'superset init' to create roles.")
                # Return with empty roles - this will cause issues but at least won't crash
                return self.guest_user_cls(token=token, roles=[])
            
            logging.debug(f"✅ Guest user assigned role: '{guest_role.name}' (has {len(guest_role.permissions)} permissions)")
            
            # Return GuestUser with the selected role
            return self.guest_user_cls(token=token, roles=[guest_role])
        
        # Replace the method
        security_manager.get_guest_user_from_token = get_guest_user_from_token_with_dynamic_role.__get__(security_manager, security_manager.__class__)
        
        # CRITICAL: Also verify and set GUEST_ROLE_NAME in app config to ensure it's used
        # This ensures the config is set even if it wasn't loaded from custom_superset_config.py
        if not hasattr(app.config, 'GUEST_ROLE_NAME') or app.config.get("GUEST_ROLE_NAME") != "Gamma":
            app.config["GUEST_ROLE_NAME"] = "Gamma"
            logging.info("✅ Set GUEST_ROLE_NAME = 'Gamma' in app config")
        else:
            logging.debug(f"✅ GUEST_ROLE_NAME already set to: {app.config.get('GUEST_ROLE_NAME')}")
        
        logging.info("✅ Overrode security_manager.get_guest_user_from_token() to support dynamic role assignment")
    except Exception as e:
        logging.error(f"❌ Failed to override get_guest_user_from_token(): {e}", exc_info=True)
        # Don't fail app startup if override fails
    
    # CRITICAL: Override sync_role_definitions to:
    # 1. Remove all permissions from Public role (ensures anonymous users cannot access dashboards/charts)
    # 2. Add drill-to-detail permissions to Gamma role (for guest users in embedded dashboards)
    try:
        from superset import security_manager
        from superset.extensions import db
        from flask_appbuilder.security.sqla.models import Role
        
        def add_drill_permissions_to_gamma_role():
            """
            CRITICAL: Dedicated function to add drill-to-detail permissions to Gamma role.
            This function:
            1. Creates permissions if they don't exist
            2. Finds or creates Gamma role
            3. Adds permissions to Gamma role
            4. Commits to database
            
            Required permissions for drill-to-detail:
            - can_drill on Dashboard (OR can_explore on Superset)
            - can_samples on Datasource
            - can_read on Dataset (for metadata access)
            - can_explore on Superset (alternative to can_drill, provides full explore access)
            """
            try:
                # Find or create Gamma role
                gamma_role = security_manager.find_role("Gamma")
                if not gamma_role:
                    logging.warning("⚠️  Gamma role not found! Attempting to create it...")
                    gamma_role = Role(name="Gamma")
                    db.session.add(gamma_role)
                    db.session.commit()
                    logging.info("✅ Created Gamma role")
                
                # Ensure permissions exist - create them if they don't
                # Permission 1: can_drill on Dashboard
                can_drill_pvm = security_manager.find_permission_view_menu("can_drill", "Dashboard")
                if not can_drill_pvm:
                    can_drill_pvm = security_manager.add_permission_view_menu("can_drill", "Dashboard")
                    db.session.commit()
                    logging.info("✅ Created permission: can_drill on Dashboard")
                
                # Permission 2: can_samples on Datasource
                can_samples_pvm = security_manager.find_permission_view_menu("can_samples", "Datasource")
                if not can_samples_pvm:
                    can_samples_pvm = security_manager.add_permission_view_menu("can_samples", "Datasource")
                    db.session.commit()
                    logging.info("✅ Created permission: can_samples on Datasource")
                
                # Refresh Gamma role to get latest permissions
                db.session.refresh(gamma_role)
                
                # Add permissions to Gamma role if not already present
                permissions_added = []
                
                if can_drill_pvm:
                    # Check if permission is already in role
                    if can_drill_pvm not in gamma_role.permissions:
                        gamma_role.permissions.append(can_drill_pvm)
                        permissions_added.append("can_drill on Dashboard")
                else:
                    logging.warning("⚠️ can_drill on Dashboard permission not found, skipping")
                
                if can_samples_pvm:
                    # Check if permission is already in role
                    if can_samples_pvm not in gamma_role.permissions:
                        gamma_role.permissions.append(can_samples_pvm)
                        permissions_added.append("can_samples on Datasource")
                else:
                    logging.warning("⚠️ can_samples on Datasource permission not found, skipping")
                
                permissions_removed = []
                
                # Remove can_explore on Superset (shows "Edit chart")
                can_explore_pvm = security_manager.find_permission_view_menu("can_explore", "Superset")
                if can_explore_pvm and can_explore_pvm in gamma_role.permissions:
                    gamma_role.permissions.remove(can_explore_pvm)
                    permissions_removed.append("can_explore on Superset")
                
                # Remove can_view_query on Dashboard (shows "View query")
                can_view_query_pvm = security_manager.find_permission_view_menu("can_view_query", "Dashboard")
                if can_view_query_pvm and can_view_query_pvm in gamma_role.permissions:
                    gamma_role.permissions.remove(can_view_query_pvm)
                    permissions_removed.append("can_view_query on Dashboard")
                
                # Remove can_view_chart_as_table on Dashboard (shows "View as table")
                can_view_table_pvm = security_manager.find_permission_view_menu("can_view_chart_as_table", "Dashboard")
                if can_view_table_pvm and can_view_table_pvm in gamma_role.permissions:
                    gamma_role.permissions.remove(can_view_table_pvm)
                    permissions_removed.append("can_view_chart_as_table on Dashboard")
                
                if permissions_removed:
                    # logging.info(f"🔒 Removed permissions from Gamma role (hides menu items): {', '.join(permissions_removed)}")
                    permissions_added.extend([f"REMOVED {p}" for p in permissions_removed])
                
                # Commit changes if any permissions were added
                # Permission 4: can_read on Dataset (required for dataset metadata access)
                can_read_dataset_pvm = security_manager.find_permission_view_menu("can_read", "Dataset")
                if not can_read_dataset_pvm:
                    can_read_dataset_pvm = security_manager.add_permission_view_menu("can_read", "Dataset")
                    db.session.commit()
                    logging.info("✅ Created permission: can_read on Dataset")
                if can_read_dataset_pvm and can_read_dataset_pvm not in gamma_role.permissions:
                    gamma_role.permissions.append(can_read_dataset_pvm)
                    logging.info("✅ Added permission: can_read on Dataset to Gamma role")
                    permissions_added.append("can_read on Dataset")
                
                # Also add can_show permission (required by @protect() for get method)
                can_show_dataset_pvm = security_manager.find_permission_view_menu("can_show", "Dataset")
                if not can_show_dataset_pvm:
                    can_show_dataset_pvm = security_manager.add_permission_view_menu("can_show", "Dataset")
                    db.session.commit()
                    logging.info("✅ Created permission: can_show on Dataset")
                
                if can_show_dataset_pvm and can_show_dataset_pvm not in gamma_role.permissions:
                    gamma_role.permissions.append(can_show_dataset_pvm)
                    logging.info("✅ Added permission: can_show on Dataset to Gamma role")
                    permissions_added.append("can_show on Dataset")
                elif can_read_dataset_pvm and can_read_dataset_pvm in gamma_role.permissions:
                    logging.debug("✅ Permission can_read on Dataset already exists in Gamma role")
                
                # Permission 5: can_read on Chart (required for drill-to-detail)
                can_read_chart_pvm = security_manager.find_permission_view_menu("can_read", "Chart")
                if not can_read_chart_pvm:
                    can_read_chart_pvm = security_manager.add_permission_view_menu("can_read", "Chart")
                    db.session.commit()
                    logging.info("✅ Created permission: can_read on Chart")
                
                if can_read_chart_pvm and can_read_chart_pvm not in gamma_role.permissions:
                    gamma_role.permissions.append(can_read_chart_pvm)
                    logging.info("✅ Added permission: can_read on Chart to Gamma role")
                    permissions_added.append("can_read on Chart")
                
                # Permission 5b: can_write on Chart (CRITICAL: required for POST /api/v1/chart/data)
                # The @protect() decorator checks method_permission_name which maps POST -> "write"
                can_write_chart_pvm = security_manager.find_permission_view_menu("can_write", "Chart")
                if not can_write_chart_pvm:
                    can_write_chart_pvm = security_manager.add_permission_view_menu("can_write", "Chart")
                    db.session.commit()
                    logging.info("✅ Created permission: can_write on Chart")
                
                if can_write_chart_pvm and can_write_chart_pvm not in gamma_role.permissions:
                    gamma_role.permissions.append(can_write_chart_pvm)
                    logging.info("✅ Added permission: can_write on Chart to Gamma role")
                    permissions_added.append("can_write on Chart")
                
                # Permission 6: can_read on Dashboard (required for drill-to-detail)
                can_read_dashboard_pvm = security_manager.find_permission_view_menu("can_read", "Dashboard")
                if not can_read_dashboard_pvm:
                    can_read_dashboard_pvm = security_manager.add_permission_view_menu("can_read", "Dashboard")
                    db.session.commit()
                    logging.info("✅ Created permission: can_read on Dashboard")
                
                if can_read_dashboard_pvm and can_read_dashboard_pvm not in gamma_role.permissions:
                    gamma_role.permissions.append(can_read_dashboard_pvm)
                    logging.info("✅ Added permission: can_read on Dashboard to Gamma role")
                    permissions_added.append("can_read on Dashboard")
                
                # Permission 6b: can_write on Dashboard (required for POST requests to dashboard endpoints)
                can_write_dashboard_pvm = security_manager.find_permission_view_menu("can_write", "Dashboard")
                if not can_write_dashboard_pvm:
                    can_write_dashboard_pvm = security_manager.add_permission_view_menu("can_write", "Dashboard")
                    db.session.commit()
                    logging.info("✅ Created permission: can_write on Dashboard")
                
                if can_write_dashboard_pvm and can_write_dashboard_pvm not in gamma_role.permissions:
                    gamma_role.permissions.append(can_write_dashboard_pvm)
                    logging.info("✅ Added permission: can_write on Dashboard to Gamma role")
                    permissions_added.append("can_write on Dashboard")
                
                # Permission 7: can_read on Superset (required for fetching datasource metadata)
                # The fetch_datasource_metadata endpoint uses @has_access which checks can_read on Superset
                can_read_superset_pvm = security_manager.find_permission_view_menu("can_read", "Superset")
                if not can_read_superset_pvm:
                    can_read_superset_pvm = security_manager.add_permission_view_menu("can_read", "Superset")
                    db.session.commit()
                    logging.info("✅ Created permission: can_read on Superset")
                
                if can_read_superset_pvm and can_read_superset_pvm not in gamma_role.permissions:
                    gamma_role.permissions.append(can_read_superset_pvm)
                    logging.info("✅ Added permission: can_read on Superset to Gamma role")
                    permissions_added.append("can_read on Superset")
                
                # Permission 8: can_log on Superset (required for activity logging)
                # This prevents "Access is Denied for: can_log on: Superset" warnings
                can_log_superset_pvm = security_manager.find_permission_view_menu("can_log", "Superset")
                if not can_log_superset_pvm:
                    can_log_superset_pvm = security_manager.add_permission_view_menu("can_log", "Superset")
                    db.session.commit()
                    logging.info("✅ Created permission: can_log on Superset")
                
                if can_log_superset_pvm and can_log_superset_pvm not in gamma_role.permissions:
                    gamma_role.permissions.append(can_log_superset_pvm)
                    logging.info("✅ Added permission: can_log on Superset to Gamma role")
                    permissions_added.append("can_log on Superset")
                
                # Permission 9: can_csv on Superset (required for CSV/PDF export)
                # This enables the "Download as CSV" and "Export to PDF" options in charts
                can_csv_superset_pvm = security_manager.find_permission_view_menu("can_csv", "Superset")
                if not can_csv_superset_pvm:
                    can_csv_superset_pvm = security_manager.add_permission_view_menu("can_csv", "Superset")
                    db.session.commit()
                    logging.info("✅ Created permission: can_csv on Superset")
                
                if can_csv_superset_pvm and can_csv_superset_pvm not in gamma_role.permissions:
                    gamma_role.permissions.append(can_csv_superset_pvm)
                    logging.info("✅ Added permission: can_csv on Superset to Gamma role")
                    permissions_added.append("can_csv on Superset")
                
                if permissions_added or permissions_removed:
                    db.session.commit()
                    logging.info(f"✅ Successfully added drill-to-detail permissions to Gamma role: {', '.join(permissions_added)}")
                    if permissions_removed:
                        logging.info(f"🔒 Removed permissions from Gamma role (hides menu items): {', '.join(permissions_removed)}")
                    return True
                else:
                    # Verify permissions are actually in the role
                    db.session.refresh(gamma_role)
                    has_can_drill = can_drill_pvm and can_drill_pvm in gamma_role.permissions
                    has_can_samples = can_samples_pvm and can_samples_pvm in gamma_role.permissions
                    has_can_read = can_read_dataset_pvm and can_read_dataset_pvm in gamma_role.permissions

                    # Check for unwanted permissions
                    can_explore_pvm = security_manager.find_permission_view_menu("can_explore", "Superset")
                    can_view_query_pvm = security_manager.find_permission_view_menu("can_view_query", "Dashboard")
                    can_view_table_pvm = security_manager.find_permission_view_menu("can_view_chart_as_table", "Dashboard")
                    
                    has_can_explore = can_explore_pvm and can_explore_pvm in gamma_role.permissions
                    has_can_view_query = can_view_query_pvm and can_view_query_pvm in gamma_role.permissions
                    has_can_view_table = can_view_table_pvm and can_view_table_pvm in gamma_role.permissions

                    # We do NOT need can_explore (that shows "Edit chart" button)
                    has_drill_access = has_can_drill and has_can_samples and has_can_read
                    if has_drill_access:
                        # Check if unwanted permissions are present
                        if has_can_explore or has_can_view_query or has_can_view_table:
                            unwanted = []
                            if has_can_explore:
                                unwanted.append("can_explore on Superset")
                            if has_can_view_query:
                                unwanted.append("can_view_query on Dashboard")
                            if has_can_view_table:
                                unwanted.append("can_view_chart_as_table on Dashboard")
                            logging.warning(
                                f"⚠️ Gamma role has unwanted permissions (may show menu items): {', '.join(unwanted)}"
                            )
                        else:
                            logging.debug("✅ Gamma role has all required permissions and no unwanted ones")
                        return True
                    else:
                        logging.warning(
                            f"⚠️ Gamma role missing drill permissions: "
                            f"can_drill={has_can_drill}, "
                            f"can_samples={has_can_samples}, can_read={has_can_read}"
                        )
                        return False
                        
            except Exception as e:
                logging.error(f"❌ Error adding drill permissions to Gamma role: {e}", exc_info=True)
                db.session.rollback()
                return False
        
        # Store original method
        original_sync_role_definitions = security_manager.sync_role_definitions
        
        def sync_role_definitions_without_public_perms():
            """Override sync_role_definitions to remove Public role permissions and add drill permissions to Gamma"""
            # Call original method first to set up default roles (this creates Gamma, Alpha, etc.)
            original_sync_role_definitions()
            
            # CRITICAL: Ensure Gamma role exists (original method should create it, but double-check)
            gamma_role = security_manager.find_role("Gamma")
            if not gamma_role:
                logging.warning("⚠️  Gamma role still not found after sync_role_definitions! Creating it...")
                gamma_role = Role(name="Gamma")
                db.session.add(gamma_role)
                db.session.commit()
                logging.info("✅ Created Gamma role in sync_role_definitions")
            
            with app.app_context():
                # 1. CRITICAL: Secure Public role for anonymous users
                public_role = security_manager.get_public_role()
                if public_role:
                    if public_role.permissions:
                        # Clear all permissions from Public role for security
                        public_role.permissions = []
                        db.session.commit()
                        logging.info("✅ Cleared Public role permissions (anonymous users blocked)")
                # 2. Add drill-to-detail permissions to Gamma role (for guest users)
                # Use dedicated function to ensure permissions are properly added
                add_drill_permissions_to_gamma_role()
        
        # Replace the method
        security_manager.sync_role_definitions = sync_role_definitions_without_public_perms
        logging.info("✅ Overrode sync_role_definitions to remove Public role permissions and add drill permissions to Gamma")
        
        # CRITICAL: Also call add_drill_permissions_to_gamma_role immediately after app initialization
        # This ensures permissions are added even if sync_role_definitions is called elsewhere
        with app.app_context():
            # First, ensure Gamma role exists
            gamma_role = security_manager.find_role("Gamma")
            if not gamma_role:
                logging.warning("⚠️  Gamma role not found! Creating it...")
                gamma_role = Role(name="Gamma")
                db.session.add(gamma_role)
                db.session.commit()
                logging.info("✅ Created Gamma role")
            
            # Now add drill permissions
            add_drill_permissions_to_gamma_role()
        
        # Add before_request hooks to ensure roles stay in correct state
        # This is a safety measure in case permissions are modified elsewhere
        
        # Track if cleanup has been done to avoid running on every request
        if not hasattr(app, '_role_cleanup_done'):
            app._role_cleanup_done = False
        
        @app.before_request
        def ensure_role_permissions_on_startup():
            """
            Ensure Public role has no permissions and Gamma role has drill permissions.
            Runs once on first request to verify and fix role permissions.
            CRITICAL: This hook must not interfere with requests - all errors are caught and logged.
            """
            # Skip for health checks, static files, and API endpoints to avoid unnecessary DB operations
            # API endpoints like /api/v1/me/ don't need role permission checks on every request
            # CRITICAL: This must be the FIRST thing we do - skip immediately for API endpoints
            try:
                # Get request path - Flask's request.path returns PATH_INFO (after DispatcherMiddleware strips /insights)
                # So /insights/api/v1/me/ becomes /api/v1/me/ in Flask's request.path
                request_path = request.path if hasattr(request, 'path') else ''
            except Exception as path_error:
                # If we can't get the path, just skip the hook to be safe
                logging.debug(f"⚠️ Could not get request path in ensure_role_permissions_on_startup: {path_error}")
                return None
            
            # CRITICAL: Skip health checks and API endpoints IMMEDIATELY - this prevents any DB operations
            # Flask sees /api/v1/me/ (DispatcherMiddleware strips /insights prefix)
            # Fast path: Check health endpoints first (most common case for health probes)
            if not request_path:  # Empty path - skip
                return None
            
            # Fast path: Check health endpoints first (most common case)
            if (request_path.endswith('/health') or 
                request_path.endswith('/healthcheck') or 
                request_path.endswith('/ping') or
                request_path == '/health' or
                request_path == '/healthcheck' or
                request_path == '/ping'):
                return None
            
            # Skip static files and API endpoints
            if (request_path.startswith('/static/') or 
                request_path.startswith('/api/') or  # This catches /api/v1/me/ after /insights is stripped
                request_path.startswith('/insights/api/')):  # Backup check in case /insights isn't stripped
                return None
            
            if not getattr(app, '_role_cleanup_done', False):
                try:
                    # CRITICAL: Don't use app.app_context() here - we're already in a request context
                    # Using app.app_context() inside a before_request hook can cause issues
                    # Just use the current request context
                    
                    # 1. SECURITY: Ensure Public role has no permissions for anonymous users
                    public_role = security_manager.get_public_role()
                    if public_role:
                        # Always clear Public role permissions for anonymous user security
                        # Guest tokens with role_name="Public" will still work if you manually
                        # add permissions in UI after startup
                        if public_role.permissions:
                            public_role.permissions = []
                            db.session.commit()
                            logging.info("✅ Cleared Public role permissions (blocks anonymous users)")
                    
                    # 2. Ensure Gamma role has correct permissions for embedded dashboards
                    gamma_role = security_manager.find_role("Gamma")
                    if gamma_role:
                        db.session.refresh(gamma_role)
                        
                        # Check required permissions
                        can_drill_pvm = security_manager.find_permission_view_menu("can_drill", "Dashboard")
                        can_samples_pvm = security_manager.find_permission_view_menu("can_samples", "Datasource")
                        can_read_pvm = security_manager.find_permission_view_menu("can_read", "Dataset")
                        
                        has_can_drill = can_drill_pvm and can_drill_pvm in gamma_role.permissions
                        has_can_samples = can_samples_pvm and can_samples_pvm in gamma_role.permissions
                        has_can_read = can_read_pvm and can_read_pvm in gamma_role.permissions if can_read_pvm else False

                        # For drill-to-detail, we need: can_drill AND can_samples AND can_read
                        # We do NOT need can_explore (shows unwanted menu items)
                        has_drill_access = has_can_drill and has_can_samples and has_can_read

                        if not has_drill_access:
                            logging.warning(
                                f"⚠️ Gamma role missing drill permissions: "
                                f"can_drill={has_can_drill}, "
                                f"can_samples={has_can_samples}, can_read={has_can_read}"
                            )
                            add_drill_permissions_to_gamma_role()
                        
                        # TODO:CRITICAL: Ensure unwanted permissions are removed
                        # remove once and then comment these out
                        # can_explore_pvm = security_manager.find_permission_view_menu("can_explore", "Superset")
                        # can_view_query_pvm = security_manager.find_permission_view_menu("can_view_query", "Dashboard")
                        # can_view_table_pvm = security_manager.find_permission_view_menu("can_view_chart_as_table", "Dashboard")
                        #
                        # removed_any = False
                        # if can_explore_pvm and can_explore_pvm in gamma_role.permissions:
                        #     gamma_role.permissions.remove(can_explore_pvm)
                        #     removed_any = True
                        # if can_view_query_pvm and can_view_query_pvm in gamma_role.permissions:
                        #     gamma_role.permissions.remove(can_view_query_pvm)
                        #     removed_any = True
                        # if can_view_table_pvm and can_view_table_pvm in gamma_role.permissions:
                        #     gamma_role.permissions.remove(can_view_table_pvm)
                        #     removed_any = True
                        #
                        # if removed_any:
                        #     db.session.commit()
                    
                    app._role_cleanup_done = True
                except Exception as e:
                    # CRITICAL: Always rollback on any exception to prevent session issues
                    db.session.rollback()
                    logging.warning(f"⚠️ Could not ensure role permissions on startup: {e}")
                    app._role_cleanup_done = True
                
                # CRITICAL: Always return None to allow request to continue
                return None
        
    except Exception as e:
        logging.error(f"❌ Failed to override sync_role_definitions: {e}", exc_info=True)
        # Don't fail app startup if override fails
    
    return app

# Flask needs to know it's under /insights for proper URL generation
APPLICATION_ROOT = "/insights"
# CRITICAL: STATIC_ASSETS_PREFIX is used in templates as {{ assets_prefix }}
# Set it to /insights so templates generate correct URLs like /insights/static/...
STATIC_ASSETS_PREFIX = "/insights"  # Must include /insights for template URL generation

# Override APP_ICON to include /insights prefix
# The navbar template (appbuilder/navbar.html) uses {{ appbuilder.app_icon }} directly
# without assets_prefix, so we need to include /insights in the path here
APP_ICON = "/insights/static/assets/images/superset-logo-horiz.png"

# Override LOGO_TARGET_PATH to include /insights prefix
# This ensures clicking the Superset logo redirects to /insights/superset/welcome/
LOGO_TARGET_PATH = "/insights/superset/welcome/"

WTF_CSRF_TIME_LIMIT = None

# Make Superset always respect reverse proxy headers
# This ensures Flask uses the correct host, protocol, port, and prefix from proxy headers
# (X-Forwarded-Host, X-Forwarded-Proto, X-Forwarded-Port, X-Forwarded-Prefix)
# CRITICAL: This prevents Flask from generating redirects with wrong domains (e.g., insights.okjeeves.tech)
# Instead, Flask will use the domain from X-Forwarded-Host header (e.g., test7.okjeeves.tech)
ENABLE_PROXY_FIX = os.getenv("ENABLE_PROXY_FIX", "true").lower() == "true"

# PROXY_FIX_CONFIG: Configure how many proxy layers to trust
# Default values are safe for single reverse proxy (Cloudflare, nginx, etc.)
# Can be overridden via environment variables for multi-proxy setups
PROXY_FIX_CONFIG = {
    "x_host": int(os.getenv("PROXY_FIX_X_HOST", "1")),      # Trust X-Forwarded-Host header (1 = trust 1 proxy)
    "x_proto": int(os.getenv("PROXY_FIX_X_PROTO", "1")),     # Trust X-Forwarded-Proto header (1 = trust 1 proxy)
    "x_port": int(os.getenv("PROXY_FIX_X_PORT", "1")),       # Trust X-Forwarded-Port header (1 = trust 1 proxy)
    "x_prefix": int(os.getenv("PROXY_FIX_X_PREFIX", "1")),   # Trust X-Forwarded-Prefix header (1 = trust 1 proxy)
    "x_for": int(os.getenv("PROXY_FIX_X_FOR", "1")),         # Trust X-Forwarded-For header (1 = trust 1 proxy)
}

SUPERSET_SECRET_KEY=os.getenv("SUPERSET_SECRET_KEY")
PRODUCTION_SECRET_KEY=os.getenv("PRODUCTION_SECRET_KEY")
ASYNC_QUERY_JWT_SECRET=PRODUCTION_SECRET_KEY
# CRITICAL: Set static URL path - Flask will automatically prepend APPLICATION_ROOT
STATIC_URL_PATH = "/static"
SUPERSET_APP_ROOT = "/insights"
ASSET_BASE_URL = ""  # Empty so Flask uses APPLICATION_ROOT

# Force Flask url_for() to use APPLICATION_ROOT
# This ensures all URLs generated in templates include /insights
PREFERRED_URL_SCHEME = "https"  # Changed from http to match production
# Flask URL prefix configuration
WEBSERVER_ADDRESS = "0.0.0.0"
WEBSERVER_PORT = 8088

# ========================
# CACHE CONFIGURATION - OPTIMIZED FOR FRESHNESS
# ========================
# IMPORTANT: Reduced cache timeouts for more up-to-date data
# Old setting was 86400s (24h) which caused stale data issues
# New settings balance performance with data freshness

# Get cache key prefix from env, or use deployment-specific default
CACHE_KEY_PREFIX = os.getenv("CACHE_KEY_PREFIX", "superset_")

# KVRocks Redis cache configuration
CACHE_CONFIG = {
    "CACHE_TYPE": "RedisCache",
    "CACHE_DEFAULT_TIMEOUT": 3*3600,  # 2 hour (reduced from 24 hours for fresher data)
    "CACHE_KEY_PREFIX": CACHE_KEY_PREFIX,
    "CACHE_REDIS_HOST": os.getenv("REDIS_HOST", "localhost"),
    "CACHE_REDIS_PORT": int(os.getenv("REDIS_PORT", "6379")),
}

# Only add password if it's set in environment variables
redis_password = os.getenv("REDIS_PASSWORD")
if redis_password:
    CACHE_CONFIG["CACHE_REDIS_PASSWORD"] = redis_password

# Only add DB number if it's set in environment variables (KVRocks might not use this)
redis_db = os.getenv("REDIS_DB")
if redis_db:
    CACHE_CONFIG["CACHE_REDIS_DB"] = int(redis_db)

# Data cache - query results
DATA_CACHE_CONFIG = CACHE_CONFIG.copy()
DATA_CACHE_CONFIG["CACHE_DEFAULT_TIMEOUT"] = 6*3600  # 6 hours (increased from 3 hours for faster loads)

# Explore form data cache - saved explorations
# INCREASED: Users often revisit the same explorations
EXPLORE_FORM_DATA_CACHE_CONFIG = CACHE_CONFIG.copy()
EXPLORE_FORM_DATA_CACHE_CONFIG["CACHE_DEFAULT_TIMEOUT"] = 12*3600  # 12 hours (increased from 6 hours)

# Filter state cache - saved dashboard filters
# Keep shorter for filter freshness, but reset on access
FILTER_STATE_CACHE_CONFIG = CACHE_CONFIG.copy()
FILTER_STATE_CACHE_CONFIG["CACHE_DEFAULT_TIMEOUT"] = 3600  # 1 hour (increased from 30 minutes)
FILTER_STATE_CACHE_CONFIG["REFRESH_TIMEOUT_ON_RETRIEVAL"] = True  # Reset timeout when accessed

# ========================
# NATIVE FILTERS OPTIMIZATION
# ========================
# Speed up filter loading with aggressive caching
NATIVE_FILTER_DEFAULT_ROW_LIMIT = 1000  # Limit filter value options
DASHBOARD_NATIVE_FILTERS_SET_OVERFLOW_TO_SCROLLBAR = True  # Better UX for many filters

# Cache filter options for faster filter loading
# This caches the list of available filter values (e.g., department list, user list)
NATIVE_FILTER_CACHE_TIMEOUT = 3600  # Cache filter options for 1 hour

# Frontend needs to know about the URL prefix
SUPERSET_WEBSERVER_ADDRESS = "0.0.0.0"
SUPERSET_WEBSERVER_PORT = 8088
SUPERSET_WEBSERVER_PROTOCOL = "http"

# Force Flask to be aware of the URL prefix for all URL generation
# CRITICAL: Enable aggressive caching for static assets (1 year = 31536000 seconds)
# Static assets have content hashes in filenames, so they can be cached forever
# This dramatically improves page load times
SEND_FILE_MAX_AGE_DEFAULT = 31536000  # 1 year cache for static assets
URL_SCHEME = "http"

# ========================
# DATABASE CONFIGURATION
# ========================
DATABASE_DIALECT = os.getenv("DATABASE_DIALECT")
DATABASE_USER = os.getenv("DATABASE_USER")
DATABASE_PASSWORD = os.getenv("DATABASE_PASSWORD")
DATABASE_HOST = os.getenv("DATABASE_HOST")
DATABASE_PORT = os.getenv("DATABASE_PORT")
DATABASE_DB = os.getenv("DATABASE_DB")

# Override the SQLAlchemy database URI
if DATABASE_PASSWORD and DATABASE_PORT and DATABASE_HOST:
    SQLALCHEMY_DATABASE_URI = (
        f"{DATABASE_DIALECT}://"
        f"{DATABASE_USER}:{DATABASE_PASSWORD}@"
        f"{DATABASE_HOST}:{DATABASE_PORT}/{DATABASE_DB}"
        "?sslmode=disable&connect_timeout=120"
    )
    
    SQLALCHEMY_ENGINE_OPTIONS = {
        "pool_pre_ping": True,
        "pool_recycle": 7200,  # Increased from 3600 to 7200 seconds (2 hours)
        "pool_timeout": 120,   # Connection pool timeout
        "pool_size": 20,       # Increased pool size for better performance
        "max_overflow": 30,    # Allow more overflow connections
        "connect_args": {
            "connect_timeout": 600,  # Increased from 30 to 120 seconds
            "sslmode": "disable"
        }
    }

# ========================
# REDIS CONFIGURATION
# ========================
REDIS_HOST = os.getenv("REDIS_HOST", "localhost")
REDIS_PORT = os.getenv("REDIS_PORT", "6379")
REDIS_PASSWORD = os.getenv("REDIS_PASSWORD", "")

# ========================
# FLASK-LIMITER CONFIGURATION (Rate Limiting)
# ========================
# Rate limiting is DISABLED to avoid NOSCRIPT errors with KVRocks
# KVRocks does NOT support Lua scripts, which Flask-Limiter requires for Redis storage
# 
# To re-enable rate limiting in the future:
# 1. Set RATELIMIT_ENABLED = True
# 2. Set AUTH_RATE_LIMITED = True
# 3. Use a real Redis instance (not KVRocks) that supports Lua scripts, OR
# 4. Use in-memory storage (works for single-instance deployments only)
#
# Disable rate limiting completely
RATELIMIT_ENABLED = False
AUTH_RATE_LIMITED = False
# Do not set RATELIMIT_STORAGE_URI - rate limiting is disabled

# Read environment variables (not class attributes)
_rabbitmq_host = os.getenv("RABBITMQ_HOST")
_rabbitmq_port = os.getenv("RABBITMQ_PORT")
_rabbitmq_user = os.getenv("RABBITMQ_USER")
_rabbitmq_password = os.getenv("RABBITMQ_PASSWORD")
_rabbitmq_vhost = os.getenv("RABBITMQ_VHOST", "/")

# Option 2: Use separate Redis instance for Celery (if you can deploy one)
_celery_redis_host = os.getenv("CELERY_REDIS_HOST")  # Separate Redis for Celery
_celery_redis_port = os.getenv("CELERY_REDIS_PORT", "6379")
_celery_redis_password = os.getenv("CELERY_REDIS_PASSWORD", "")

# Determine broker_url and result_backend based on available options
# Priority: RabbitMQ > Separate Redis > KVRocks (with warnings)
if _rabbitmq_host:
    # Option 1: Use RabbitMQ as broker (recommended for KVRocks users)
    # RabbitMQ doesn't require Lua scripts, so it works with any Redis-compatible cache
    # IMPORTANT: URL-encode username and password to handle special characters (e.g., dots, @, etc.)
    if _rabbitmq_password:
        # URL-encode username and password to handle special characters like dots, @, etc.
        encoded_user = quote(_rabbitmq_user, safe='')
        encoded_password = quote(_rabbitmq_password, safe='')
        _broker_url = f"amqp://{encoded_user}:{encoded_password}@{_rabbitmq_host}:{_rabbitmq_port}{_rabbitmq_vhost}"
    else:
        encoded_user = quote(_rabbitmq_user, safe='')
        _broker_url = f"amqp://{encoded_user}@{_rabbitmq_host}:{_rabbitmq_port}{_rabbitmq_vhost}"
    # Use KVRocks for result backend (simple key-value, no Lua needed)
    _redis_password = os.getenv("REDIS_PASSWORD", "")
    if _redis_password:
        _result_backend = f"redis://:{_redis_password}@{REDIS_HOST}:{REDIS_PORT}/1"
    else:
        _result_backend = f"redis://{REDIS_HOST}:{REDIS_PORT}/1"
elif _celery_redis_host:
    # Option 2: Use separate Redis instance for Celery (with full Lua support)
    if _celery_redis_password:
        _broker_url = f"redis://:{_celery_redis_password}@{_celery_redis_host}:{_celery_redis_port}/0"
        _result_backend = f"redis://:{_celery_redis_password}@{_celery_redis_host}:{_celery_redis_port}/0"
    else:
        _broker_url = f"redis://{_celery_redis_host}:{_celery_redis_port}/0"
        _result_backend = f"redis://{_celery_redis_host}:{_celery_redis_port}/0"
else:
    # Fallback: Use KVRocks (will have NOSCRIPT errors - NOT RECOMMENDED)
    warnings.warn(
        "Using KVRocks as Celery broker. KVRocks has limited Lua script support, "
        "which will cause NOSCRIPT errors. Consider using RabbitMQ or a separate Redis instance. "
        "See KVROCKS_CELERY_SOLUTION.md for details.",
        UserWarning,
        stacklevel=2
    )
    _redis_password = os.getenv("REDIS_PASSWORD", "")
    if _redis_password:
        _broker_url = f"redis://:{_redis_password}@{REDIS_HOST}:{REDIS_PORT}/0"
        _result_backend = f"redis://:{_redis_password}@{REDIS_HOST}:{REDIS_PORT}/0"
    else:
        _broker_url = f"redis://{REDIS_HOST}:{REDIS_PORT}/0"
        _result_backend = f"redis://{REDIS_HOST}:{REDIS_PORT}/0"


class CeleryConfig:
    # IMPORTANT: Only valid Celery configuration attributes should be class attributes
    # broker_url and result_backend are computed above and assigned here
    broker_url = _broker_url  # CRITICAL: Set broker URL from computed value
    result_backend = _result_backend
    
    # Log broker configuration at module load time (for debugging)
    _logger = logging.getLogger(__name__)
    _logger.info(f"🔧 CeleryConfig initialized with broker_url: {_broker_url[:50]}..." if len(_broker_url) > 50 else f"🔧 CeleryConfig initialized with broker_url: {_broker_url}")
    _logger.info(f"🔧 CeleryConfig initialized with result_backend: {_result_backend[:50]}..." if len(_result_backend) > 50 else f"🔧 CeleryConfig initialized with result_backend: {_result_backend}")

    # Import tasks that Celery workers need to execute
    # CRITICAL: Must explicitly import async_queries module for tasks to be registered
    imports = (
        "superset.sql_lab",
        "superset.tasks.scheduler",
        "superset.tasks.thumbnails",
        "superset.tasks.cache",
        "superset.tasks.async_queries",  # Required for async chart/dashboard queries
    )

    # Worker configuration
    worker_prefetch_multiplier = 1  # Prefetch 1 task at a time for fair distribution
    task_acks_late = True  # Acknowledge tasks after completion (safer)
    broker_transport_options = {
        "visibility_timeout": 3600,  # 1 hour
        "retry_policy": {
            "timeout": 10.0,  # Increased from 5.0 for unstable connections
            "max_retries": 5,  # Increased from 3 for unstable connections
        },
        "health_check_interval": 30,
        "socket_keepalive": True,
        "socket_keepalive_options": {},
        # Connection pool settings to maintain stable connections
        "connection_pool_kwargs": {
            "retry_on_timeout": True,
            "health_check_interval": 30,
            "decode_responses": False,  # Keep binary responses for compatibility
            "socket_connect_timeout": 30,  # 30 seconds for initial connection
            "socket_timeout": 30,  # 30 seconds for socket operations
        },
        # Limit connections to avoid script caching issues across pools
        "max_connections": 10,
        # Ensure kombu uses a single connection for script operations
        "single_client": False,  # Allow multiple clients but share script cache
        # RabbitMQ-specific: heartbeat to keep connection alive
        "heartbeat": 3*600,  # 10 minutes heartbeat (for RabbitMQ)
    }
    
    # Result backend options (same as broker for consistency)
    result_backend_transport_options = {
        "retry_policy": {
            "timeout": 5.0,
            "max_retries": 3,
        },
        "health_check_interval": 30,
        "socket_keepalive": True,
        "socket_keepalive_options": {},
        "connection_pool_kwargs": {
            "retry_on_timeout": True,
            "health_check_interval": 30,
            "decode_responses": False,
        },
        "max_connections": 10,
    }
    
    # Additional Celery settings to handle Redis script issues
    # These ensure Celery can recover from NOSCRIPT errors
    task_reject_on_worker_lost = True  # Reject tasks if worker dies
    task_acks_on_failure_or_timeout = True  # Acknowledge failed tasks
    
    # Broker connection retry settings
    # This helps when Redis is temporarily unavailable or scripts need reloading
    # Also helps with RabbitMQ connection stability (especially through tunnels/proxies)
    broker_connection_retry = True
    broker_connection_retry_on_startup = True  # Retry on startup (important for script loading)
    broker_connection_max_retries = 20  # Increased retries for unstable connections (tunnels, proxies)
    broker_connection_retry_delay = 3.0  # Wait 3 seconds between retries (increased for stability)
    
    broker_pool_limit = 10  # Limit connection pool size
    
    # Connection timeout settings (important for RabbitMQ)
    # These help prevent timeout errors when connecting to RabbitMQ
    broker_connection_timeout = 30  # 30 seconds timeout for initial connection
    
    # RabbitMQ-specific connection settings
    # These help with unstable connections (e.g., through tunnels, proxies, cloudflared)
    broker_heartbeat = 4*600  # 10 minutes heartbeat to keep connection alive

    # Task rate limiting and time limits
    task_annotations = {
        "sql_lab.get_sql_results": {
            "rate_limit": "100/s",
        },
        "load_chart_data_into_cache": {
            "rate_limit": "20/s",  # Limit chart data queries
            "soft_time_limit": 600,  # 10 minutes soft timeout
            "time_limit": 660,  # 11 minutes hard timeout
        },
        "load_explore_json_into_cache": {
            "rate_limit": "20/s",  # Limit explore queries
            "soft_time_limit": 600,  # 10 minutes soft timeout
            "time_limit": 660,  # 11 minutes hard timeout
        },
    }

    # Scheduled tasks (for reports, alerts, etc.)
    beat_schedule = {
        "reports.scheduler": {
            "task": "reports.scheduler",
            "schedule": crontab(minute="*", hour="*"),  # Every minute
        },
        "reports.prune_log": {
            "task": "reports.prune_log",
            "schedule": crontab(minute=0, hour=0),  # Daily at midnight
        },
        # Refresh specific dashboards every 12 hours
        "refresh-dashboard-cache": {
            "task": "superset.tasks.cache.refresh_dashboard_cache",
            "schedule": crontab(minute=0, hour="*/12"),  # Every 12 hours (at 00:00 and 12:00)
        },
    }

# Set Celery configuration
CELERY_CONFIG = CeleryConfig

# ========================
# CHART DATA PERFORMANCE - OPTIMIZED
# ========================
# INCREASED: For faster embedded dashboard loads, cache chart data longer
# Chart data that doesn't change frequently can be cached for better performance
CHART_DATA_CACHE_TIMEOUT = 6*3600     # Chart data cache for 6 hours (increased from 4 hours)
RESULTS_BACKEND_TIMEOUT = os.getenv(
    "RESULTS_BACKEND_TIMEOUT", 3*3600
)  # Results backend timeout (1 hour, increased from 40 minutes)

# Optimize Playwright to use only headless browser (saves ~250MB disk space)
WEBDRIVER_TYPE = "playwright"
WEBDRIVER_OPTION_ARGS = [
    "--disable-dev-shm-usage",  # Prevent shared memory issues
    "--no-sandbox",  # Required in containers
    "--disable-gpu",  # Not needed for screenshots
    "--disable-software-rasterizer",
]

# ========================
# SQL LAB RESULTS BACKEND (for async query results storage)
# ========================
RESULTS_BACKEND_CONFIG = {
    "CACHE_TYPE": "RedisCache",
    "CACHE_DEFAULT_TIMEOUT": RESULTS_BACKEND_TIMEOUT,
    "CACHE_KEY_PREFIX": "superset_results_",
    "CACHE_REDIS_HOST": REDIS_HOST,
    "CACHE_REDIS_PORT": int(REDIS_PORT) if REDIS_PORT else 6379,
    "CACHE_REDIS_DB": "2",  # Use DB 2 for SQL Lab results (separate from other caches)
}
# Add password if set
redis_password = os.getenv("REDIS_PASSWORD", "")
if redis_password:
    RESULTS_BACKEND_CONFIG["CACHE_REDIS_PASSWORD"] = redis_password

# Create RedisCache instance from config (RESULTS_BACKEND requires a cache object, not a dict)
RESULTS_BACKEND = RedisCache(
    host=RESULTS_BACKEND_CONFIG["CACHE_REDIS_HOST"],
    port=RESULTS_BACKEND_CONFIG["CACHE_REDIS_PORT"],
    password=RESULTS_BACKEND_CONFIG.get("CACHE_REDIS_PASSWORD"),
    db=int(RESULTS_BACKEND_CONFIG["CACHE_REDIS_DB"]),
    key_prefix=RESULTS_BACKEND_CONFIG["CACHE_KEY_PREFIX"],
    default_timeout=RESULTS_BACKEND_CONFIG["CACHE_DEFAULT_TIMEOUT"],
)

# Enable MessagePack for faster serialization (KVRocks supports binary data)
RESULTS_BACKEND_USE_MSGPACK = True

# Store cache keys in metadata DB for better cache invalidation
# This allows Superset to track which cache keys are associated with which datasets
# Enables selective cache invalidation when data changes
STORE_CACHE_KEYS_IN_METADATA_DB = True

# NOTE: EXPLORE_FORM_DATA_CACHE_CONFIG is already defined above with optimized timeout (2 hours)
# Duplicate definition removed to avoid confusion

# Additional caching for faster dashboard loads - OPTIMIZED FOR SPEED
# INCREASED: Thumbnails rarely change, cache longer for faster dashboard list loads
THUMBNAIL_CACHE_CONFIG = {
    "CACHE_TYPE": "RedisCache",
    "CACHE_DEFAULT_TIMEOUT": 24*3600,  # 24 hours for thumbnails (increased for faster loads)
    "CACHE_KEY_PREFIX": "thumbnail_",
    "CACHE_REDIS_HOST": REDIS_HOST,
    "CACHE_REDIS_PORT": REDIS_PORT,
    "CACHE_REDIS_DB": "1",
}

# Metadata cache for faster loads - OPTIMIZED FOR SPEED
# INCREASED: Dataset/table metadata rarely changes, cache longer for faster loads
METADATA_CACHE_CONFIG = {
    "CACHE_TYPE": "RedisCache",
    "CACHE_DEFAULT_TIMEOUT": 12*3600,  # 12 hours for metadata (increased for faster loads)
    "CACHE_KEY_PREFIX": "metadata_",
    "CACHE_REDIS_HOST": REDIS_HOST,
    "CACHE_REDIS_PORT": REDIS_PORT,
    "CACHE_REDIS_DB": "1",
}

# NOTE: Removed DASHBOARD_METADATA_CACHE_CONFIG and DATASET_METADATA_CACHE_CONFIG
# These are not standard Superset configs and were causing issues with dataset metadata
# loading in embedded dashboards (drill-to-detail). Standard cache configs above are sufficient.

# ========================
# SPA MODE CONFIGURATION
# ========================
# CRITICAL: Enable SPA mode to get the modern React interface
SPA_MODE = True
ENABLE_SPA_MODE = True

# ========================
# IFRAME EMBEDDING CONFIG
# ========================
# Enhanced feature flags for iframe embedding with drill-to-detail
FEATURE_FLAGS = {
    # CRITICAL: Enable SPA mode in feature flags
    "SPA_MODE": True,
    "ENABLE_REACT_CRUD_VIEWS": True,
    "FEATURE_AG_GRID_TABLE_ENABLED": True,
    
    # Core embedding features
    "EMBEDDED_SUPERSET": True,
    "EMBEDDABLE_CHARTS": True,
    "EMBEDDED_SUPERSET_DEBUG": True,
    "DASHBOARD_NATIVE_FILTERS": True,
    # GLOBAL_ASYNC_QUERIES: Controls async execution for chart/dashboard queries
    # Set to False to force all chart queries to run synchronously
    # SQL Lab queries are controlled by database.allow_run_async setting (per database)
    "GLOBAL_ASYNC_QUERIES": os.getenv("GLOBAL_ASYNC_QUERIES", "True").lower() == "true",  # Enable/disable via env var
    "ENABLE_TEMPLATE_PROCESSING": True,
    
    # Drill-to-detail and interaction features
    "DRILL_TO_DETAIL": True,
    "DRILL_BY": True,
    "DASHBOARD_CROSS_FILTERS": True,
    "HORIZONTAL_FILTER_BAR": True,
    "DASHBOARD_RBAC": True,
    
    # Chart interaction features for drill-down
    "CHART_PLUGINS_EXPERIMENTAL": True,
    "ENABLE_EXPLORE_DRAG_AND_DROP": True,
    "ENABLE_ADVANCED_DATA_TYPES": True,
    
    # Modal and popup features for drill-to-detail
    "ENABLE_JAVASCRIPT_CONTROLS": True,
    
    # UI features
    "ALERT_REPORTS": True,          # Enable Reports & Alerts (scheduled emails/dashboards)
    "ALERT_REPORT_TABS": True,      # Show email report tabs
    "ALERTS_ATTACH_REPORTS": True,  # Enable email attachments (requires Pillow + Selenium)
    "DISABLE_SHARE_CHART": True,    # Hide share buttons in embedded
    "DISABLE_EDIT_CHART": True,     # Hide edit chart in embedded
    "THUMBNAILS": True,             # Keep thumbnails for dashboard preview
    "OMNIBAR": True,                # Keep omnibar for search
    
    # =============================================
    # EMAIL/SMTP CONFIGURATION FOR REPORTS & ALERTS
    # =============================================
    # REQUIRED: Configure these settings to enable email reports
    "EMAIL_NOTIFICATIONS": True,
    "SMTP_HOST": os.getenv("SMTP_HOST", "smtp.gmail.com"),  # Your SMTP server
    "SMTP_STARTTLS": True,
    "SMTP_SSL": False,
    "SMTP_USER": os.getenv("SMTP_USER", "your-email@gmail.com"),  # Your email
    "SMTP_PORT": int(os.getenv("SMTP_PORT", "587")),
    "SMTP_PASSWORD": os.getenv("SMTP_PASSWORD", "your-app-password"),  # App password, not regular password
    "SMTP_MAIL_FROM": os.getenv("SMTP_MAIL_FROM", "superset@yourcompany.com"),  # From address
    
    # Disable analytics tracking that causes external redirects
    "SCARF_ANALYTICS": False,
    "DISABLE_DATASET_SOURCE_EDIT": True,  # Can't edit datasets in embedded
    
    # SQL Lab features - fix autocomplete and query editor
    "SQLLAB_BACKEND_PERSISTENCE": True,  # Enable query editor state persistence
    "ENABLE_TEMPLATE_REMOVE_FILTERS": True,  # Template processing
    
    # Performance & Caching features for fast iframe loads
    "DASHBOARD_CACHE_WARMUP": True,  # Pre-warm cache for faster loads
    # "DYNAMIC_PLUGINS": True,  # Enable dynamic plugin loading
    "DASHBOARD_VIRTUALIZATION": True,  # Virtualize large dashboards
    "PRESTO_EXPAND_DATA": False,  # Disable for better performance
    "CACHE_IMPERSONATION": True,  # Cache impersonation for faster auth
    "CACHE_QUERY_BY_USER": True,  # Cache queries per user for speed
    "CACHE_DASHBOARD_QUERIES": True,  # Cache dashboard query results
    "CACHE_CHART_QUERIES": True,  # Cache individual chart queries
    "ENABLE_DASHBOARD_CACHE": True,  # Enable dashboard-level caching
}


# WebSocket transport - fallback to polling if WebSocket server not available
# Set to "polling" if you don't want to run the WebSocket server
GLOBAL_ASYNC_QUERIES_TRANSPORT = os.getenv("GLOBAL_ASYNC_QUERIES_TRANSPORT", "ws")  # Use WebSocket for real-time updates
GLOBAL_ASYNC_QUERIES_POLLING_DELAY = int(os.getenv("GLOBAL_ASYNC_QUERIES_POLLING_DELAY", "500"))  # 500ms polling delay if using polling

# Async query timeout configuration (in milliseconds for frontend)
# Overall timeout for async queries (default: 1 minute)
GLOBAL_ASYNC_QUERIES_TIMEOUT_MS = int(os.getenv("GLOBAL_ASYNC_QUERIES_TIMEOUT_MS", "60000"))  # 60 seconds = 60000ms
# Timeout to detect stuck queries - if no events received at all (default: 30 seconds)
GLOBAL_ASYNC_QUERIES_NO_ACTIVITY_TIMEOUT_MS = int(os.getenv("GLOBAL_ASYNC_QUERIES_NO_ACTIVITY_TIMEOUT_MS", "30000"))  # 30 seconds = 30000ms

# If GLOBAL_ASYNC_QUERIES_WEBSOCKET_URL is explicitly set, use it
if os.getenv("GLOBAL_ASYNC_QUERIES_WEBSOCKET_URL"):
    GLOBAL_ASYNC_QUERIES_WEBSOCKET_URL = os.getenv("GLOBAL_ASYNC_QUERIES_WEBSOCKET_URL")
else:
    # Auto-detect from environment or use defaults
    websocket_host = os.getenv("WEBSOCKET_HOST")
    websocket_port = os.getenv("WEBSOCKET_PORT", "8080")
    
    # Determine protocol: use wss for HTTPS, ws for HTTP
    # Check if we're in production (HTTPS) by looking at SUPERSET_WEBSERVER_PROTOCOL or environment
    websocket_protocol = os.getenv("WEBSOCKET_PROTOCOL")
    if not websocket_protocol:
        # Auto-detect: if SUPERSET_WEBSERVER_PROTOCOL is https, use wss
        if os.getenv("SUPERSET_WEBSERVER_PROTOCOL", "").lower() == "https":
            websocket_protocol = "wss"
        else:
            websocket_protocol = "ws"
    
    # If host is not set, try to detect from SUPERSET_WEBSERVER_DOMAIN or use localhost
    if not websocket_host:
        websocket_host = os.getenv("SUPERSET_WEBSERVER_DOMAIN") or os.getenv("WEBSOCKET_HOST", "localhost")
    
    # Construct WebSocket URL with /insights prefix
    # Note: Remove trailing slash as WebSocket connections work better without it
    GLOBAL_ASYNC_QUERIES_WEBSOCKET_URL = f"{websocket_protocol}://{websocket_host}:{websocket_port}/insights"

# CORS for iframe embedding
ENABLE_CORS = True
# Use the working CORS configuration from your old setup
# Include all domains that need to access the API
ALLOWED_ORIGINS_STR = os.getenv(
    "ALLOWED_ORIGINS",
    "http://localhost:8088,http://localhost:9000,https://insights.314ecorp.tech,https://okjeeves.tech,https://test7.okjeeves.tech,https://test8.okjeeves.tech,https://testinsights.314ecorp.tech"
)
ALLOWED_ORIGINS = [origin.strip() for origin in ALLOWED_ORIGINS_STR.split(",") if origin.strip()]

# Flask-CORS origin configuration
# Flask-CORS natively supports regex patterns in the origins list
# It will automatically detect and match regex patterns
# IMPORTANT: Include base domain explicitly AND regex pattern for subdomains
# CRITICAL: Use a single regex pattern that matches both base domain and all subdomains
CORS_ORIGINS = ALLOWED_ORIGINS + [
    r"https?://([a-zA-Z0-9-]+\.)*okjeeves\.tech(:?\d+)?$",   # Match okjeeves.tech and ALL subdomains (*.okjeeves.tech)
    r"https?://([a-zA-Z0-9-]+\.)*okjeeves\.app(:?\d+)?$",    # Match okjeeves.app and ALL subdomains (*.okjeeves.app)
    r"https?://([a-zA-Z0-9-]+\.)*314ecorp\.tech(:?\d+)?$",   # Match 314ecorp.tech and ALL subdomains (*.314ecorp.tech)
    r"https?://([a-zA-Z0-9-]+\.)*veritable\.work(:?\d+)?$",  # Match veritable.work and ALL subdomains (*.veritable.work)
    r"https?://([a-zA-Z0-9-]+\.)*dexit\.tech(:?\d+)?$",      # Match dexit.tech and ALL subdomains (*.dexit.tech)
    r"http://localhost(:?\d+)?$",                            # Match localhost with optional port
]

CORS_OPTIONS = {
    "allow_headers": ["Content-Type", "Authorization", "X-GuestToken", "X-CSRF-Token", "Accept", "Origin"],
    "expose_headers": ["Content-Type", "X-GuestToken", "Set-Cookie"], 
    "origins": CORS_ORIGINS,  # Use list with regex patterns - Flask-CORS supports this natively
    "supports_credentials": True,  # CRITICAL: Allow credentials (cookies, auth headers)
    "methods": ["GET", "POST", "OPTIONS", "PUT", "DELETE", "PATCH"],
    "max_age": 6000,
    "send_wildcard": False,  # Don't send Access-Control-Allow-Origin: * when credentials are used
    "vary_header": True,  # Add Vary: Origin header for proper caching
}

# Security headers for iframe embedding - Allow framing from allowed origins
HTTP_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-XSS-Protection": "1; mode=block",
    "X-Frame-Options": "ALLOWALL",
}

# ========================
# DRILL-TO-DETAIL CONFIG
# ========================
# Enable drill-to-detail functionality in iframe
DRILL_TO_DETAIL_TIME_RANGE = "P1W"  # Default time range for drill-down
DRILL_TO_DETAIL_LIMIT = 10000       # Maximum rows for drill-to-detail

# Chart interaction settings
SUPERSET_WEBSERVER_TIMEOUT = 600    # Increased from 300 to 600 seconds (10 minutes)
SQLLAB_TIMEOUT = 600                # Increased from 300 to 600 seconds
SQLLAB_ASYNC_TIME_LIMIT_SEC = 600   # Increased from 300 to 600 seconds

# ========================
# SQL LAB CONFIGURATION
# ========================
# Fix "Unable to migrate query editor state" error
SQLLAB_BACKEND_PERSISTENCE = True  # Enable backend persistence for SQL Lab
SQLLAB_SAVE_WARNING_MESSAGE = None  # Disable save warning

# SQL Lab query settings
SQL_MAX_ROW = 100000  # Maximum rows to return
SQLLAB_DEFAULT_DBID = None  # No default database
DISPLAY_MAX_ROW = 10000  # Maximum rows to display

# Query Search Limit - helps with autocomplete
QUERY_SEARCH_LIMIT = 10000  # Increase from default

# SQL Lab autocomplete settings
SQLLAB_QUERY_COST_ESTIMATE_TIMEOUT = 10  # Timeout for cost estimates

# Enable modal popups for drill-to-detail (works in iframe)
ENABLE_JAVASCRIPT_CONTROLS = True
PREVENT_UNSAFE_DB_CONNECTIONS = False  # Allow drill queries

# Disable Talisman for iframe embedding
TALISMAN_ENABLED = False

# Disable Content Security Policy warning
CONTENT_SECURITY_POLICY_WARNING = False

# ========================
# AUTH & SECURITY
# ========================
# Get SECRET_KEY from environment variable
# CRITICAL: Handle base64-encoded keys for JWT token compatibility
# If SECRET_KEY is base64-encoded, decode it to match token creation service
# CRITICAL: Check multiple env vars for backward compatibility
# Priority: SECRET_KEY > SUPERSET_SECRET_KEY > PRODUCTION_SECRET_KEY
# This ensures old pods with only SUPERSET_SECRET_KEY still work
raw_secret_key = os.getenv("SECRET_KEY") or os.getenv("SUPERSET_SECRET_KEY") or os.getenv("PRODUCTION_SECRET_KEY")
SECRET_KEY = raw_secret_key

# Check if SECRET_KEY is base64-encoded and decode if needed
# This ensures JWT tokens created with decoded key can be verified
if raw_secret_key and (raw_secret_key.endswith('=') or raw_secret_key.endswith('==')):
    try:
        # Try to decode base64 key
        decoded_bytes = base64.b64decode(raw_secret_key, validate=True)
        # Use decoded bytes as string (latin1 preserves all bytes)
        SECRET_KEY = decoded_bytes.decode('latin1')
        logging.info(f"🔐 Decoded base64-encoded SECRET_KEY for JWT token compatibility (length: {len(decoded_bytes)} bytes)")
    except Exception:
        # Not valid base64, use as-is
        SECRET_KEY = raw_secret_key
        logging.debug(f"🔐 Using SECRET_KEY as-is (not base64-encoded)")

# Helper function to extend secret to at least 32 bytes by repeating it
def extend_secret_to_32_bytes(secret: str) -> str:
    """Extend a secret to at least 32 bytes by repeating it deterministically"""
    if not secret:
        return secret
    if len(secret) >= 32:
        return secret
    # Repeat the secret until we have at least 32 bytes
    multiplier = (32 // len(secret)) + 1
    extended = (secret * multiplier)[:32]
    return extended

# Custom encrypted field adapter using the staging decryption key



class MultiKeyEncryptedType(EncryptedType):
    """
    Custom EncryptedType that tries multiple key formats for decryption.
    This handles cases where the database was encrypted with:
    - Base64 string key (as-is)
    - Base64 string key (decoded to bytes)
    - Raw string key
    """
    
    def __init__(self, *args, key, **kwargs):
        # Store the original key
        self._original_key = key
        # Try to determine the correct key format
        # First, try the key as-is (for base64 keys that should be used directly)
        # Then try decoded version if it's base64
        self._decryption_keys = [key]
        
        # If key looks like base64, also try decoded version
        if key and (key.endswith('=') or key.endswith('==')):
            try:
                decoded_bytes = base64.b64decode(key, validate=True)
                # Try latin1 encoding (preserves all bytes)
                decoded_latin1 = decoded_bytes.decode('latin1')
                self._decryption_keys.append(decoded_latin1)
                _encryption_logger.debug(
                    f"Added decoded base64 key variant (latin1, {len(decoded_bytes)} bytes)"
                )
            except Exception:
                pass
        
        # Initialize with the first key (will try others on decrypt failure)
        super().__init__(*args, key=key, **kwargs)
    
    def process_result_value(self, value, dialect):
        """Override to try multiple keys if decryption fails"""
        if value is None:
            return None
        
        # Try each key variant
        last_error = None
        for key_variant in self._decryption_keys:
            try:
                # Temporarily set the key
                original_key = self.key
                self.key = key_variant
                # Try to decrypt
                result = super().process_result_value(value, dialect)
                # If successful, restore key and return
                self.key = original_key
                if key_variant != self._original_key:
                    _encryption_logger.debug(
                        f"Successfully decrypted using key variant "
                        f"(length={len(key_variant)}, format={'decoded' if key_variant != self._original_key else 'original'})"
                    )
                return result
            except (ValueError, UnicodeDecodeError) as e:
                last_error = e
                # Restore original key
                self.key = self._original_key
                continue
            except Exception as e:
                # For other errors, log and continue
                last_error = e
                self.key = self._original_key
                continue
        
        # All keys failed
        _encryption_logger.error(
            f"Failed to decrypt with all key variants. "
            f"Tried {len(self._decryption_keys)} variants. "
            f"Last error: {type(last_error).__name__}: {str(last_error)[:100]}"
        )
        raise ValueError('Invalid decryption key') from last_error


class ProductionDecryptionAdapter(AbstractEncryptedFieldAdapter):
    # Class variable to track if we've already logged the key info (only log once per app startup)
    _key_info_logged = False
    
    def create(
        self,
        app_config: Optional[dict[str, Any]],
        *args: list[Any],
        **kwargs: Optional[dict[str, Any]],
    ) -> TypeDecorator:

        production_key = os.getenv("PRODUCTION_SECRET_KEY")
        secret_key = SECRET_KEY
        superset_key = os.getenv("SUPERSET_SECRET_KEY")
        
        # Get the key (priority: PRODUCTION_SECRET_KEY > SECRET_KEY > SUPERSET_SECRET_KEY)
        raw_key = production_key or secret_key or superset_key
        
        if not raw_key:
            raise ValueError(
                "No decryption key found. Set PRODUCTION_SECRET_KEY, SECRET_KEY, "
                "or SUPERSET_SECRET_KEY environment variable."
            )
        
        # Handle base64-encoded keys
        # CRITICAL: EncryptedType's AesEngine expects the raw key bytes
        # The decrypt function base64-decodes the encrypted VALUE, not the KEY
        # So if the key is base64-encoded, we must decode it to get the raw bytes
        # Then convert to a string format that EncryptedType can use
        decryption_key = raw_key
        is_base64 = False
        if raw_key.endswith('=') or raw_key.endswith('=='):
            try:
                # Validate and decode base64 key to get raw bytes
                decoded_bytes = base64.b64decode(raw_key, validate=True)
                # CRITICAL: EncryptedType's AesEngine uses the key directly
                # The decrypt function base64-decodes the VALUE, not the KEY
                # So the KEY must be the raw bytes that were used for encryption
                # EncryptedType constructor expects a string, but internally converts to bytes
                # Use latin1 encoding to preserve all byte values (0-255) exactly
                # When EncryptedType uses key.encode('latin1'), we get the original bytes back
                decryption_key = decoded_bytes.decode('latin1')
                is_base64 = True
                # Only log base64 detection once
                if not ProductionDecryptionAdapter._key_info_logged:
                    _encryption_logger.debug(
                    f"Detected base64-encoded key - decoded to {len(decoded_bytes)} bytes, "
                    f"converted to latin1 string (preserves all bytes)"
                )
            except Exception as e:
                # Not valid base64, use as regular string
                if not ProductionDecryptionAdapter._key_info_logged:
                    _encryption_logger.warning(
                        f"Key looks like base64 but decode failed: {e}, using as-is"
                    )
                decryption_key = raw_key
        
        # Log key info only once per app startup (not for every encrypted field)
        if not ProductionDecryptionAdapter._key_info_logged:
            key_source = (
            "PRODUCTION_SECRET_KEY"
            if production_key
            else "SECRET_KEY"
            if secret_key
            else "SUPERSET_SECRET_KEY"
        )
            _encryption_logger.debug(
            f"Using {key_source} for decryption "
            f"(length={len(decryption_key)}, "
            f"format={'base64' if is_base64 else 'string'}, "
            f"first_char={decryption_key[0] if decryption_key else 'N/A'}, "
            f"last_char={decryption_key[-1] if decryption_key else 'N/A'})"
        )
            ProductionDecryptionAdapter._key_info_logged = True
        
        return MultiKeyEncryptedType(*args, key=decryption_key, **kwargs)

# Use our custom adapter for encrypted fields
SQLALCHEMY_ENCRYPTED_FIELD_TYPE_ADAPTER = ProductionDecryptionAdapter

async_query_jwt_secret = os.getenv("ASYNC_QUERY_JWT_SECRET") or SECRET_KEY
if async_query_jwt_secret and len(async_query_jwt_secret) < 32:
    # Extend the user's secret to 32 bytes by repeating it deterministically
    # This allows you to use your 20-character secret - it will be extended automatically
    original_length = len(async_query_jwt_secret)
    async_query_jwt_secret = extend_secret_to_32_bytes(async_query_jwt_secret)
    # logging.info(f"🔐 Extended JWT secret from {original_length} to {len(async_query_jwt_secret)} bytes")
GLOBAL_ASYNC_QUERIES_JWT_SECRET = async_query_jwt_secret

# JWT Cookie configuration for async queries
# CRITICAL: Cookie must be accessible to WebSocket connections
# Set path to "/" to make cookie available to all paths (including WebSocket on different port)
GLOBAL_ASYNC_QUERIES_JWT_COOKIE_NAME = "async-token"
GLOBAL_ASYNC_QUERIES_JWT_COOKIE_SECURE = False  # Set to True in production with HTTPS
GLOBAL_ASYNC_QUERIES_JWT_COOKIE_SAMESITE = "Lax"  # Allow cookie to be sent with WebSocket
GLOBAL_ASYNC_QUERIES_JWT_COOKIE_DOMAIN = None  # None means current domain (works for localhost)

# ========================
# ASYNC QUERIES CACHE BACKEND (Redis Streams for Event Storage)
# ========================
# CRITICAL: This Redis connection is used for async query event streams (xrange/xadd)
GLOBAL_ASYNC_QUERIES_CACHE_BACKEND = {
    "CACHE_TYPE": "RedisCache",
    "CACHE_REDIS_HOST": REDIS_HOST,
    "CACHE_REDIS_PORT": int(REDIS_PORT) if REDIS_PORT else 6379,
    "CACHE_REDIS_DB": 4,  # Use DB 4 for async query event streams (separate from other caches)
    "CACHE_DEFAULT_TIMEOUT": 300,
    "CACHE_REDIS_SSL": False,
}
# Add password if set
if REDIS_PASSWORD:
    GLOBAL_ASYNC_QUERIES_CACHE_BACKEND["CACHE_REDIS_PASSWORD"] = REDIS_PASSWORD

# Async query stream configuration
GLOBAL_ASYNC_QUERIES_REDIS_STREAM_PREFIX = "async-events-"
GLOBAL_ASYNC_QUERIES_REDIS_STREAM_LIMIT = 1000
GLOBAL_ASYNC_QUERIES_REDIS_STREAM_LIMIT_FIREHOSE = 10000

# JWT Authentication configuration (optional - enables Bearer token support)
JWT_ACCESS_TOKEN_EXPIRES = 86400  # 24 Hours
JWT_REFRESH_TOKEN_EXPIRES = 2592000  # 30 days

# Additional JWT settings for guest tokens
JWT_SECRET_KEY = SECRET_KEY
JWT_ALGORITHM = "HS256"

# WebDriver base URL for screenshot generation
# Use localhost for local development, or set WEBDRIVER_BASEURL env var for production
# Must include /insights prefix for proper routing
SUPERSET_PORT = os.getenv("SUPERSET_PORT", "8088")
WEBDRIVER_BASEURL = os.getenv(
    "WEBDRIVER_BASEURL",
    f"http://localhost:{SUPERSET_PORT}/insights"
)
WEBDRIVER_BASEURL_USER_FRIENDLY = os.getenv(
    "WEBDRIVER_BASEURL_USER_FRIENDLY",
    WEBDRIVER_BASEURL
)
# Guest token JWT audience - use same base URL as WebDriver
# CRITICAL: If GUEST_TOKEN_JWT_AUDIENCE env var is set, use it (allows override for token creation service compatibility)
# Otherwise, fallback to WEBDRIVER_BASEURL or get_url_host() at runtime
# The token creation service at demo2.okjeeves.app creates tokens with aud="http://superset:8088/"
# So we need to either:
# 1. Set GUEST_TOKEN_JWT_AUDIENCE="http://superset:8088/" to match token creation
# 2. OR make token creation service use the public URL
GUEST_TOKEN_JWT_AUDIENCE = os.getenv("GUEST_TOKEN_JWT_AUDIENCE", None)  # None = use get_url_host() at runtime

FAB_ADD_SECURITY_VIEWS = True  # Required for Flask-AppBuilder security views
SUPERSET_LOG_VIEW = True  # Required for Superset log viewing endpoint
# Frontend configuration - ensure the frontend knows about URL prefix
def bootstrap_overrides(bootstrap_data):
    """
    Add URL prefix information to bootstrap data.
    This function modifies the data that becomes bootstrapData.common.conf in the frontend.
    """
    # CRITICAL: Set APPLICATION_ROOT - this becomes bootstrapData.common.conf.APPLICATION_ROOT
    # The frontend setupClient.ts reads this and sets it as baseUrl for SupersetClient
    bootstrap_data["conf"]["APPLICATION_ROOT"] = "/insights"
    bootstrap_data["conf"]["SERVER_ROOT"] = "/insights"
    
    # Webserver configuration
    bootstrap_data["conf"]["SUPERSET_WEBSERVER_ADDRESS"] = "0.0.0.0"
    bootstrap_data["conf"]["SUPERSET_WEBSERVER_PORT"] = 8088
    bootstrap_data["conf"]["SUPERSET_WEBSERVER_PROTOCOL"] = "http"
    # bootstrap_data["conf"]["SUPERSET_WEBSERVER_BASEURL"] = "/insights"  # Removed to prevent double prefix

    # Static assets - templates use STATIC_ASSETS_PREFIX as {{ assets_prefix }}
    # CRITICAL: STATIC_ASSETS_PREFIX must be /insights so templates generate correct URLs
    bootstrap_data["conf"]["STATIC_ASSETS_BASE_URL"] = "/insights/static"
    bootstrap_data["conf"]["STATIC_ASSETS_PREFIX"] = "/insights"  # Must match STATIC_ASSETS_PREFIX config
    
    # Basic webserver config
    bootstrap_data["conf"]["WEBSERVER_ADDRESS"] = "0.0.0.0"
    bootstrap_data["conf"]["WEBSERVER_PORT"] = 8088
    
    # Timeouts and CORS
    bootstrap_data["conf"]["SUPERSET_WEBSERVER_TIMEOUT"] = 600
    bootstrap_data["conf"]["ENABLE_CORS"] = True
    
    # CRITICAL: Do NOT send SUPERSET_WEBSERVER_DOMAINS to frontend
    # This is only used for backend redirect domain preservation
    # Sending it to frontend causes domain sharding issues where subdomains get lost
    # The frontend should always use window.location.hostname directly
    # If SUPERSET_WEBSERVER_DOMAINS is in bootstrap_data, remove it
    if "SUPERSET_WEBSERVER_DOMAINS" in bootstrap_data["conf"]:
        del bootstrap_data["conf"]["SUPERSET_WEBSERVER_DOMAINS"]
    
    # WebSocket URL - CRITICAL: Dynamically set based on actual request domain
    # This handles multiple domains routing to the same backend (e.g., test7.okjeeves.tech, testinsights.314ecorp.tech)
    # The frontend reads GLOBAL_ASYNC_QUERIES_WEBSOCKET_URL from bootstrap data
    
    # Get the configured WebSocket URL (from config or environment)
    ws_url = bootstrap_data["conf"].get("GLOBAL_ASYNC_QUERIES_WEBSOCKET_URL", "")
    
    # CRITICAL: Detect domain from actual request (for multi-domain support)
    # This allows different domains to use their own WebSocket URL
    domain = None
    protocol = "ws"
    
    if has_request_context():
        # Get domain from actual request (handles multiple domains)
        request_host = request.host or ""
        request_scheme = request.scheme or "http"
        
        # Extract domain from request host (remove port if present)
        if request_host and ":" in request_host:
            domain = request_host.split(":")[0]
        else:
            domain = request_host
        
        # Determine protocol: wss for https, ws for http
        protocol = "wss" if request_scheme == "https" else "ws"
        
        # Debug log removed - uncomment for troubleshooting WebSocket URL detection
        # print(f"🌐 Detected request domain: {domain}, scheme: {request_scheme}, protocol: {protocol}")
    
    # Fallback to environment variable if no request context
    if not domain:
        domain = os.getenv("SUPERSET_WEBSERVER_DOMAIN") or ""
        protocol = "wss" if os.getenv("SUPERSET_WEBSERVER_PROTOCOL", "").lower() == "https" else "ws"
        
        # If domain contains a full URL, extract just the domain
        if domain:
            domain = domain.replace("https://", "").replace("http://", "").replace("wss://", "").replace("ws://", "")
            if "/" in domain:
                domain = domain.split("/")[0]
            if ":" in domain:
                domain = domain.split(":")[0]
    
    # Construct WebSocket URL dynamically based on request domain
    # CRITICAL: In production behind reverse proxy, WebSocket should use same domain/port as main app
    # Don't include port 8080 unless explicitly configured (for local dev)
    if domain and domain != "localhost" and domain != "127.0.0.1":
        # Production: Use same domain as request, same port (or no port if behind proxy)
        # Check if WebSocket port is explicitly set and different from main app port
        websocket_port_env = os.getenv("WEBSOCKET_PORT")
        if websocket_port_env and websocket_port_env != "8080":
            # Explicit port configured - use it
            ws_url = f"{protocol}://{domain}:{websocket_port_env}/insights"
        else:
            # Extract port from request if available AND it's not a default port
            if has_request_context() and ":" in request.host:
                request_port = request.host.split(":")[1]
                # Only include port if it's not a default port (80 for HTTP, 443 for HTTPS)
                if request_port not in ("80", "443"):
                    ws_url = f"{protocol}://{domain}:{request_port}/insights"
                else:
                    # Default port - don't include it (proxy handles it)
                    ws_url = f"{protocol}://{domain}/insights"
            else:
                # Behind reverse proxy - no port needed
                ws_url = f"{protocol}://{domain}/insights"
        bootstrap_data["conf"]["GLOBAL_ASYNC_QUERIES_WEBSOCKET_URL"] = ws_url
        # Debug log removed - uncomment for troubleshooting WebSocket URL configuration
        # print(f"🔧 Set WebSocket URL dynamically: {ws_url} (from request domain: {domain})")
    elif "localhost" in ws_url or "127.0.0.1" in ws_url or not ws_url:
        # Local dev: use explicit port
        websocket_host = os.getenv("WEBSOCKET_HOST") or domain or "localhost"
        websocket_port = os.getenv("WEBSOCKET_PORT", "8080")
        websocket_protocol = os.getenv("WEBSOCKET_PROTOCOL") or protocol
        ws_url = f"{websocket_protocol}://{websocket_host}:{websocket_port}/insights"
        bootstrap_data["conf"]["GLOBAL_ASYNC_QUERIES_WEBSOCKET_URL"] = ws_url
        # Debug log removed - uncomment for troubleshooting WebSocket URL fallback
        # print(f"🔧 Set WebSocket URL (fallback): {ws_url}")
    
    # Add async query timeout configs to bootstrap data
    bootstrap_data["conf"]["GLOBAL_ASYNC_QUERIES_TIMEOUT_MS"] = GLOBAL_ASYNC_QUERIES_TIMEOUT_MS
    bootstrap_data["conf"]["GLOBAL_ASYNC_QUERIES_NO_ACTIVITY_TIMEOUT_MS"] = GLOBAL_ASYNC_QUERIES_NO_ACTIVITY_TIMEOUT_MS
    
    # CRITICAL: Ensure guest token is always sent with ALL requests (including exports)
    # This is especially important for proxied domains
    bootstrap_data["conf"]["GUEST_TOKEN_AUTO_REFRESH"] = True
    bootstrap_data["conf"]["GUEST_TOKEN_HEADER_NAME"] = GUEST_TOKEN_HEADER_NAME
    
    # CRITICAL: Force all API endpoints to include /insights prefix
    # This ensures exports and other API calls use the correct URL
    # Note: Frontend already hardcodes /insights in getChartDataUri(), so this is just for consistency
    bootstrap_data["conf"]["SUPERSET_WEBSERVER_PREFIX"] = "/insights"
    
    return bootstrap_data

COMMON_BOOTSTRAP_OVERRIDES_FUNC = bootstrap_overrides

# Guest token configuration for iframe
# Using Gamma role for embedded dashboards
# Note: Gamma role has limited permissions but works for embedded dashboards
GUEST_ROLE_NAME = "Gamma"
# CRITICAL: Ensure GUEST_TOKEN_JWT_SECRET is always set, even if SECRET_KEY is None
# Fallback to SUPERSET_SECRET_KEY for backward compatibility with old deployments
GUEST_TOKEN_JWT_SECRET = SECRET_KEY or os.getenv("SUPERSET_SECRET_KEY") or os.getenv("PRODUCTION_SECRET_KEY")
GUEST_TOKEN_JWT_ALGO = "HS256"
GUEST_TOKEN_HEADER_NAME = "X-GuestToken"
GUEST_TOKEN_JWT_EXP_SECONDS = int(os.getenv("SUPERSET_GUEST_TOKEN_JWT_EXP_SECONDS", "86400"))

# Enable guest users to have drill-to-detail permissions
# This ensures Gamma role has necessary permissions for drill functionality
ENABLE_DRILL_TO_DETAIL_FOR_GUESTS = True

# Enable guest token authentication
ENABLE_GUEST_TOKEN = True


# Configure Talisman for iframe embedding
TALISMAN_CONFIG = {
    "content_security_policy": {
        "frame-ancestors": ["*"],  # Allow embedding in any iframe
    },
    "force_https": False
}

# Basic auth settings
AUTH_USER_REGISTRATION = False
AUTH_USER_REGISTRATION_ROLE = "Public"

# Set to None   → Anonymous users can't access anything (SECURE ✅)
PUBLIC_ROLE_LIKE = None  # SECURE: Anonymous users have NO access
PRESERVE_PUBLIC_ROLE_PERMISSIONS = True  # Guest tokens CAN use Public role

# CSRF settings - Completely disable CSRF protection
WTF_CSRF_ENABLED = False
WTF_CSRF_SSL_STRICT = False
WTF_CSRF_TIME_LIMIT = None
WTF_CSRF_METHODS = []

# Session configuration to prevent stale user loading issues
# INCREASED: From 30 minutes to 8 hours for longer sessions
PERMANENT_SESSION_LIFETIME = 28800  # 8 hours (was 1800 = 30 minutes)
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SECURE = False  # Set to True in production with HTTPS
SESSION_COOKIE_SAMESITE = "Lax"
SESSION_COOKIE_PATH = "/insights"  # Ensure cookies are scoped to URL prefix
WTF_CSRF_COOKIE_PATH = "/insights"

# Flask-AppBuilder URL prefix handling - ensure proper redirect behavior
# CRITICAL: Configure Flask-AppBuilder for SPA mode
SILENCE_FAB = False  # Silence Flask-AppBuilder warnings
FAB_ADD_SECURITY_VIEWS = True  # Keep security views for authentication
FAB_ADD_SECURITY_PERMISSION_VIEW = False
FAB_ADD_SECURITY_PERMISSION_VIEWS_VIEW = False 
FAB_ADD_SECURITY_VIEW_MENU_VIEW = False

SUPERSET_WEBSERVER_DOMAINS = {"okjeeves.tech", "okjeeves.app", "veritable.work", "dexit.tech", "314ecorp.tech"}

PREFERRED_URL_SCHEME = os.getenv("PREFERRED_URL_SCHEME", "http")
SERVER_NAME = None  # CRITICAL: None = use request domain, prevents hardcoded domain in redirects
USE_X_SENDFILE = False

FAB_STATIC_FOLDER = "../superset/static/appbuilder"
FAB_STATIC_URL_PATH = "/appbuilder"

# Force all authentication views to use SPA mode
FAB_AUTH_LIMITED_REG = False
FAB_AUTH_TYPE = 1  # Database authentication
FAB_SECURITY_MANAGER_CLASS = "superset.security.SupersetSecurityManager"

# ========================
# LOGGING
# ========================
LOG_LEVEL = "INFO"
ENABLE_TIME_ROTATE = True

# Set up logger for API request tracking
api_logger = logging.getLogger('superset.api_requests')
api_logger.setLevel(logging.INFO)

# Suppress common development warnings
logging.getLogger("sqlalchemy_utils.types.encrypted").setLevel(logging.WARNING)
logging.getLogger("root").setLevel(logging.ERROR)  # This will hide the LocalProxy warning

# Suppress noisy logs
logging.getLogger("werkzeug").setLevel(logging.WARNING)  # Reduce werkzeug INFO logs (health endpoint)
logging.getLogger("superset.stats_logger").setLevel(logging.WARNING)  # Suppress stats_logger DEBUG logs

# Suppress Flask-AppBuilder API route registration logs
logging.getLogger("flask_appbuilder.api").setLevel(logging.WARNING)  # Suppress "Registering route" INFO logs
logging.getLogger("flask_appbuilder.baseviews").setLevel(logging.WARNING)  # Suppress "Registering route" INFO logs
logging.getLogger("flask_appbuilder.base").setLevel(logging.WARNING)  # Suppress "Registering class" INFO logs

logging.getLogger("parsedatetime").setLevel(logging.WARNING)  # Suppress DEBUG logs from parsedatetime

logging.getLogger("selenium").setLevel(logging.ERROR)  # Only show ERROR, suppress WARNING
logging.getLogger("superset.utils.webdriver").setLevel(logging.ERROR)  # Suppress WebDriver warnings
logging.getLogger("superset.utils.screenshots").setLevel(logging.ERROR)  # Suppress screenshot warnings
logging.getLogger("superset.tasks.thumbnails").setLevel(logging.ERROR)  # Suppress thumbnail task warnings
