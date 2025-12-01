import logging
import os
from urllib.parse import quote
import uuid
from celery.schedules import crontab
from flask_caching.backends.rediscache import RedisCache
from superset.config import *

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
    
    # DEBUG: Log registered routes after Flask-AppBuilder initialization
    # DISABLED: Removed verbose route logging to reduce log noise
    # Uncomment below if route debugging is needed
    # @app.before_request
    # def log_registered_routes_once():
    #     """Log registered routes once on first request (for debugging)"""
    #     if not hasattr(app, '_routes_logged'):
    #         import logging
    #         logger = logging.getLogger(__name__)
    #         try:
    #             routes = []
    #             for rule in app.url_map.iter_rules():
    #                 routes.append(f"{rule.rule} -> {rule.endpoint}")
    #             logger.info(f"📋 Registered Flask routes ({len(routes)} total):")
    #             # Log routes matching /superset or /welcome
    #             relevant_routes = [r for r in routes if '/superset' in r or '/welcome' in r or '/explore' in r]
    #             if relevant_routes:
    #                 for route in relevant_routes[:20]:  # Limit to first 20
    #                     logger.info(f"   {route}")
    #             else:
    #                 logger.warning("⚠️  No routes found matching /superset, /welcome, or /explore")
    #             app._routes_logged = True
    #         except Exception as e:
    #             logger.warning(f"⚠️  Could not log routes: {e}")
    
    # Rate limiting is disabled (RATELIMIT_ENABLED = False)
    # This prevents NOSCRIPT errors with KVRocks which doesn't support Lua scripts
    # Flask-Limiter will still be initialized but won't enforce any rate limits
    try:
        limiter = getattr(app, 'limiter', None)
        if limiter:
            # Check if rate limiting is actually disabled
            if not getattr(app.config, 'RATELIMIT_ENABLED', True):
                logging.info("✅ Rate limiting is disabled (RATELIMIT_ENABLED = False)")
            else:
                logging.warning("⚠️  Rate limiting is enabled but KVRocks doesn't support Lua scripts")
    except Exception as e:
        # Don't fail if we can't check limiter
        logging.debug(f"Could not check Flask-Limiter status: {e}")
    
    # Note: Health endpoint exemption is not needed since rate limiting is disabled
    # But we keep this code in case rate limiting is re-enabled in the future
    # This is safe and won't cause any issues even with rate limiting disabled
    try:
        from flask import request
        
        @app.before_request
        def exempt_health_from_rate_limiting():
            """Exempt health endpoints from rate limiting (if enabled)"""
            # Only set flag if rate limiting is actually enabled
            if getattr(app.config, 'RATELIMIT_ENABLED', False):
                path = request.path
                # Exempt /health and /insights/health endpoints
                if path in ['/health', '/insights/health'] or path.endswith('/health'):
                    # Temporarily disable rate limiting for this request
                    # Flask-Limiter checks this via decorators, so we need to set a flag
                    request._rate_limit_exempt = True
    except Exception as e:
        # Don't fail if we can't configure exemption - rate limiting is disabled anyway
        logging.debug(f"Could not configure health endpoint exemption: {e}")
    
    @app.before_request
    def log_incoming_requests():
        """Log all incoming API requests and check for /insights prefix"""
        from flask import request
        import logging
        
        path = request.path
        method = request.method
        is_api_call = '/api/' in path
        
        if is_api_call:
            # Check if /insights prefix is present in the full URL or script_root
            # When APPLICATION_ROOT is set, request.path is relative to the root,
            # so we need to check request.script_root or the full URL
            full_url = request.url
            script_root = request.script_root or ''
            has_insights = '/insights' in full_url or script_root == '/insights'
            
            if not has_insights:
                # Log missing /insights prefix - use logging instead of print for better control
                logging.warning(
                    f"❌ INCOMING API REQUEST MISSING /insights PREFIX: "
                    f"{method} {path} (Full URL: {full_url}, Script Root: {script_root}, Referer: {request.referrer or 'N/A'})"
                )
            # Don't log successful API calls to reduce noise - they're working correctly
        # Skip logging health endpoint and static files (too noisy)
        elif not path.endswith('/health') and not path.startswith('/static/') and logging.getLogger().isEnabledFor(logging.DEBUG):
            logging.debug(f"Request: {method} {path}")
    
    @app.after_request
    def fix_redirects_preserve_insights(response):
        """
        Ensure ALL redirects preserve /insights prefix AND original request domain.
        This prevents domain changes (e.g., test7.okjeeves.tech → insights.okjeeves.tech)
        """
        from flask import request
        
        # CRITICAL: OPTIONS requests (CORS preflight) must NOT be modified
        # Browsers don't allow redirects on preflight requests
        if request.method == 'OPTIONS':
            return response
        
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
                import sys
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
            
            # CRITICAL: Fix domain changes in full URLs
            # If redirect contains a full URL with a different domain, replace with original request domain
            if location.startswith("http://") or location.startswith("https://"):
                try:
                    from urllib.parse import urlparse, urlunparse
                    parsed = urlparse(location)
                    redirect_domain = parsed.netloc.split(":")[0]  # Remove port if present
                    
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
                        
                        # Only replace if both domains are under allowed domains (same parent domain)
                        # This ensures we only fix domain changes within the same domain family
                        if allowed_domains and redirect_is_allowed and original_is_allowed:
                            # Reconstruct URL with original domain
                            new_netloc = original_domain
                            if ":" in parsed.netloc:
                                # Preserve port from redirect URL if present
                                port = parsed.netloc.split(":")[1]
                                new_netloc = f"{original_domain}:{port}"
                            
                            # Use original scheme
                            new_scheme = original_scheme
                            
                            # Reconstruct the URL
                            location = urlunparse((
                                new_scheme,
                                new_netloc,
                                parsed.path,
                                parsed.params,
                                parsed.query,
                                parsed.fragment
                            ))
                            logging.warning(f"🔧 Fixed domain in redirect: {original_location} → {location} (preserved original domain: {original_domain})")
                except Exception as e:
                    logging.warning(f"⚠️ Could not fix domain in redirect URL: {e}", exc_info=True)
            
            # CRITICAL: Check if location is a malformed URL (full URL embedded in path)
            # Pattern: /path/to/page/https//domain.com/path
            if "/https//" in location or "/http//" in location or "/https://" in location or "/http://" in location:
                logging.error(f"❌ [fix_redirects_preserve_insights] DETECTED MALFORMED Location header: {location}")
                logging.error(f"    Original request: {request.method} {request.path}")
                logging.error(f"    Request URL: {request.url}")
                logging.error(f"    Referer: {request.referrer}")
                logging.error(f"    Full request headers: {dict(request.headers)}")
                # Extract the correct path from the malformed URL
                import re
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
                    logging.error(f"    Fixed malformed Location: {original_location} → {location}")
                else:
                    logging.error(f"    Could not fix malformed Location header!")
            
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
        if response.content_type and 'text/html' in response.content_type:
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
                import re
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
        import functools
        
        # Store original method
        original_dataset_get = DatasetRestApi.get
        
        @functools.wraps(original_dataset_get)
        def dataset_get_with_guest_access(self, pk: int, **kwargs):
            """
            Override DatasetRestApi.get() to allow guest users to access dataset metadata
            if the dataset is used in any chart accessible to the guest user.
            """
            from superset import security_manager
            
            # Check if user is a guest user
            is_guest = hasattr(g, 'user') and g.user and hasattr(g.user, 'is_guest_user') and g.user.is_guest_user
            logging.info(f"🔍 [DatasetRestApi.get] Guest access check: dataset_id={pk}, is_guest={is_guest}")
            
            if is_guest:
                # For guest users, check if dataset is used in accessible charts
                try:
                    logging.info(f"🔵 [DatasetRestApi.get] Entered try block for guest user, dataset {pk}")
                    # Get guest token resources from g.user.resources (NOT g.guest_token_resources!)
                    # CRITICAL: Guest token resources are stored in g.user.resources by the auth middleware
                    guest_token_resources = getattr(g.user, 'resources', [])
                    logging.info(f"📋 [DatasetRestApi.get] Guest token resources: {len(guest_token_resources)} resources, types={[r.get('type') for r in guest_token_resources]}")
                    
                    # Find charts that use this dataset and are accessible to guest
                    accessible_chart_ids = []
                    logging.info(f"🔍 [DatasetRestApi.get] Starting to check accessible charts for dataset {pk}")
                    for resource in guest_token_resources:
                        if resource.get('type') == 'chart':
                            accessible_chart_ids.append(resource.get('id'))
                        elif resource.get('type') == 'dashboard':
                            # Get charts from dashboard
                            dashboard_id = resource.get('id')
                            logging.info(f"🔍 [DatasetRestApi.get] Checking dashboard {dashboard_id} for charts")
                            try:
                                # Import models
                                from superset.models.dashboard import Dashboard
                                from superset.models.embedded_dashboard import EmbeddedDashboard
                                
                                # Try to parse as UUID first
                                dashboard_uuid = None
                                if isinstance(dashboard_id, str):
                                    try:
                                        dashboard_uuid = uuid.UUID(dashboard_id)
                                    except (ValueError, TypeError):
                                        pass
                                
                                # CRITICAL: UUID in guest token is EmbeddedDashboard UUID, not Dashboard UUID
                                if dashboard_uuid:
                                    # Try EmbeddedDashboard UUID first (most common case)
                                    embedded_dashboard = db.session.query(EmbeddedDashboard).filter(
                                        EmbeddedDashboard.uuid == dashboard_uuid
                                    ).first()

                                    if embedded_dashboard:
                                        # Get dashboard through embedded relationship
                                        dashboard = embedded_dashboard.dashboard
                                        logging.info(f"✅ [DatasetRestApi.get] Found dashboard via EmbeddedDashboard UUID: dashboard_id={dashboard.id}")
                                    else:
                                        # Fallback: try Dashboard UUID (if Dashboard has uuid field)
                                        dashboard = db.session.query(Dashboard).filter(Dashboard.uuid == dashboard_uuid).first()
                                        if dashboard:
                                            logging.info(f"✅ [DatasetRestApi.get] Found dashboard via Dashboard UUID: dashboard_id={dashboard.id}")
                                        else:
                                            logging.warning(f"⚠️  [DatasetRestApi.get] Dashboard UUID {str(dashboard_uuid)} not found in EmbeddedDashboard or Dashboard tables")
                                else:
                                    # Dashboard ID is an integer - query by id
                                    dashboard = db.session.query(Dashboard).filter(Dashboard.id == dashboard_id).first()
                                
                                if dashboard:
                                    # Refresh dashboard to ensure slices are loaded
                                    db.session.refresh(dashboard)
                                    # Access charts through dashboard.slices relationship
                                    charts = dashboard.slices
                                    
                                    # Fallback: try direct query if slices is empty
                                    if not charts:
                                        logging.warning(f"⚠️  [DatasetRestApi.get] dashboard.slices is empty, trying direct query")
                                        from superset.models.core import dashboard_slices
                                        chart_ids = db.session.query(dashboard_slices.c.slice_id).filter(
                                            dashboard_slices.c.dashboard_id == dashboard.id
                                        ).all()
                                        if chart_ids:
                                            chart_id_list = [cid[0] for cid in chart_ids]
                                            charts = db.session.query(Slice).filter(Slice.id.in_(chart_id_list)).all()
                                            logging.info(f"📊 [DatasetRestApi.get] Found {len(charts)} charts via direct query")
                                    
                                    logging.info(f"📊 [DatasetRestApi.get] Dashboard {dashboard_id} has {len(charts)} charts")
                                    accessible_chart_ids.extend([str(chart.id) for chart in charts])
                                    logging.info(f"📊 [DatasetRestApi.get] Found {len(charts)} charts in dashboard {dashboard_id}, total accessible_chart_ids: {len(accessible_chart_ids)}")
                                else:
                                    logging.warning(f"⚠️  [DatasetRestApi.get] Dashboard {dashboard_id} not found")
                            except Exception as dashboard_error:
                                logging.error(f"❌ [DatasetRestApi.get] Error getting charts from dashboard {dashboard_id}: {dashboard_error}", exc_info=True)
                    
                    # Check if dataset is used in any accessible chart
                    # Check if we have any accessible charts
                    if accessible_chart_ids:
                        dataset_used = db.session.query(Slice).filter(
                            Slice.datasource_id == pk,
                            Slice.id.in_([int(cid) for cid in accessible_chart_ids if cid.isdigit()])
                        ).first()
                    else:
                        dataset_used = None
                        logging.info(f"⚠️  [DatasetRestApi.get] No accessible charts found for dataset {pk}, cannot grant access")

                    if dataset_used:
                        logging.info(f"✅ [DatasetRestApi.get] Dataset {pk} is accessible to guest user via chart/dashboard")
                        # Temporarily bypass DatasourceFilter for guest users
                        # Save original base_filters
                        original_filters = self.base_filters.copy()
                        try:
                            # Remove DatasourceFilter temporarily
                            self.base_filters = [
                                f for f in self.base_filters 
                                if not (isinstance(f, list) and len(f) > 1 and 'DatasourceFilter' in str(f[1]))
                            ]
                            # Call original method
                            logging.info(f"🚀 [DatasetRestApi.get] Calling original_dataset_get for dataset {pk} (DatasourceFilter bypassed)")
                            try:
                                return original_dataset_get(self, pk, **kwargs)
                            except Exception as call_error:
                                logging.error(f"❌ [DatasetRestApi.get] original_dataset_get FAILED for dataset {pk}: {type(call_error).__name__}: {call_error}", exc_info=True)
                                raise
                        finally:
                            # Restore original filters
                            self.base_filters = original_filters
                    else:
                        # Dataset not accessible to guest user
                        return self.response_404()
                except Exception as e:
                    logging.error(f"Error checking guest access to dataset {pk}: {e}", exc_info=True)
                    # Fallback: try original method (might fail with 404, which is acceptable)
                    return original_dataset_get(self, pk, **kwargs)
            else:
                # Regular user - use original method
                return original_dataset_get(self, pk, **kwargs)
        
        # Replace the method while preserving decorators
        DatasetRestApi.get = dataset_get_with_guest_access
        # Copy metadata from original method to preserve Flask-AppBuilder decorators
        dataset_get_with_guest_access.__dict__.update(original_dataset_get.__dict__)
        if hasattr(original_dataset_get, '__wrapped__'):
            dataset_get_with_guest_access.__wrapped__ = original_dataset_get.__wrapped__
        
        logging.info("✅ Overrode DatasetRestApi.get() to allow guest users to access dataset metadata")
    except Exception as e:
        logging.error(f"❌ Failed to override DatasetRestApi.get(): {e}", exc_info=True)
        # Don't fail app startup if override fails
    
    # CRITICAL: Override security_manager.raise_for_access to allow guest users to access charts/datasources
    # Guest users should be able to access resources specified in their guest token
    try:
        from superset import security_manager
        from superset.exceptions import SupersetSecurityException
        from flask import g
        import functools
        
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
                
                # For datasources, check if they're used in accessible charts
                if datasource:
                    datasource_id = str(datasource.id) if hasattr(datasource, 'id') else None
                    
                    # Get all accessible chart IDs from guest token
                    accessible_chart_ids = []
                    for resource in guest_token_resources:
                        if resource.get('type') == 'chart':
                            accessible_chart_ids.append(str(resource.get('id', '')))
                        elif resource.get('type') == 'dashboard':
                            # Get charts from dashboard
                            dashboard_id = resource.get('id')
                    if accessible_chart_ids and datasource_id:
                        try:
                            from superset.models.slice import Slice
                            from superset.extensions import db
                            chart_using_datasource = db.session.query(Slice).filter(
                                Slice.datasource_id == int(datasource_id) if datasource_id and datasource_id.isdigit() else False,
                                Slice.id.in_([int(cid) for cid in accessible_chart_ids if cid.isdigit()])
                            ).first()
                            
                            if chart_using_datasource:
                                # Datasource is used in an accessible chart - allow access
                                return
                        except Exception:
                            pass
                    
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
                                try:
                                    from superset.models.slice import Slice
                                    from superset.extensions import db
                                    charts = db.session.query(Slice).join(
                                        Slice.dashboards
                                        ).filter(
                                        Slice.dashboards.any(id=int(dashboard_id)) if dashboard_id and str(dashboard_id).isdigit() else False
                                    ).all()
                                    accessible_chart_ids.extend([str(chart.id) for chart in charts])
                                except Exception:
                                    pass
                        
                        if accessible_chart_ids and datasource_id:
                            try:
                                from superset.models.slice import Slice
                                from superset.extensions import db
                                chart_using_datasource = db.session.query(Slice).filter(
                                    Slice.datasource_id == int(datasource_id) if datasource_id.isdigit() else False,
                                    Slice.id.in_([int(cid) for cid in accessible_chart_ids if cid.isdigit()])
                                ).first()
                                
                                if chart_using_datasource:
                                    # Query context is for an accessible chart - allow access
                                    return
                            except Exception:
                                pass
                    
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
    
    # CRITICAL: Override sync_role_definitions to:
    # 1. Remove all permissions from Public role (ensures anonymous users cannot access dashboards/charts)
    # 2. Add drill-to-detail permissions to Gamma role (for guest users in embedded dashboards)
    try:
        from superset import security_manager
        from superset.extensions import db
        
        def add_drill_permissions_to_gamma_role():
            """
            CRITICAL: Dedicated function to add drill-to-detail permissions to Gamma role.
            This function:
            1. Creates permissions if they don't exist
            2. Finds or creates Gamma role
            3. Adds permissions to Gamma role
            4. Commits to database
            
            Required permissions for drill-to-detail:
            - can_drill on Dashboard
            - can_samples on Datasource
            """
            try:
                # Find or create Gamma role
                gamma_role = security_manager.find_role("Gamma")
                if not gamma_role:
                    logging.error("❌ Gamma role not found! Cannot add drill permissions.")
                    return False
                
                # Ensure permissions exist - create them if they don't
                # Permission 1: can_drill on Dashboard
                can_drill_pvm = security_manager.find_permission_view_menu("can_drill", "Dashboard")
                if not can_drill_pvm:
                    # Create the permission if it doesn't exist
                    try:
                        can_drill_pvm = security_manager.add_permission_view_menu("can_drill", "Dashboard")
                        db.session.commit()
                        logging.info("✅ Created permission: can_drill on Dashboard")
                    except Exception as e:
                        logging.warning(f"⚠️ Could not create can_drill permission: {e}", exc_info=True)
                        # Try to find it again in case it was created by another process
                        can_drill_pvm = security_manager.find_permission_view_menu("can_drill", "Dashboard")
                
                # Permission 2: can_samples on Datasource
                can_samples_pvm = security_manager.find_permission_view_menu("can_samples", "Datasource")
                if not can_samples_pvm:
                    # Create the permission if it doesn't exist
                    try:
                        can_samples_pvm = security_manager.add_permission_view_menu("can_samples", "Datasource")
                        db.session.commit()
                        logging.info("✅ Created permission: can_samples on Datasource")
                    except Exception as e:
                        logging.warning(f"⚠️ Could not create can_samples permission: {e}", exc_info=True)
                        # Try to find it again in case it was created by another process
                        can_samples_pvm = security_manager.find_permission_view_menu("can_samples", "Datasource")
                
                # Refresh Gamma role to get latest permissions
                db.session.refresh(gamma_role)
                
                # Add permissions to Gamma role if not already present
                permissions_added = []
                
                if can_drill_pvm:
                    # Check if permission is already in role
                    if can_drill_pvm not in gamma_role.permissions:
                        gamma_role.permissions.append(can_drill_pvm)
                        permissions_added.append("can_drill on Dashboard")
                        # Only log when actually adding permissions, not when already present
                        # logging.info("✅ Adding can_drill on Dashboard to Gamma role")
                    # else:
                    #     logging.debug("✅ Gamma role already has can_drill on Dashboard")
                else:
                    logging.warning("⚠️ can_drill on Dashboard permission not found, skipping")
                
                if can_samples_pvm:
                    # Check if permission is already in role
                    if can_samples_pvm not in gamma_role.permissions:
                        gamma_role.permissions.append(can_samples_pvm)
                        permissions_added.append("can_samples on Datasource")
                else:
                    logging.warning("⚠️ can_samples on Datasource permission not found, skipping")
                
                # Commit changes if any permissions were added
                # Permission 3: can_read on Dataset (required for dataset metadata access)
                can_read_dataset_pvm = security_manager.find_permission_view_menu("can_read", "Dataset")
                if not can_read_dataset_pvm:
                    try:
                        can_read_dataset_pvm = security_manager.add_permission_view_menu("can_read", "Dataset")
                        db.session.commit()
                        logging.info("✅ Created permission: can_read on Dataset")
                    except Exception as e:
                        logging.warning(f"⚠️ Could not create can_read permission: {e}", exc_info=True)
                        can_read_dataset_pvm = security_manager.find_permission_view_menu("can_read", "Dataset")
                if can_read_dataset_pvm and can_read_dataset_pvm not in gamma_role.permissions:
                    gamma_role.permissions.append(can_read_dataset_pvm)
                    logging.info("✅ Added permission: can_read on Dataset to Gamma role")
                    permissions_added.append("can_read on Dataset")
                elif can_read_dataset_pvm and can_read_dataset_pvm in gamma_role.permissions:
                    logging.debug("✅ Permission can_read on Dataset already exists in Gamma role")
                if permissions_added:
                    db.session.commit()
                    logging.info(f"✅ Successfully added drill-to-detail permissions to Gamma role: {', '.join(permissions_added)}")
                    return True
                else:
                    # Verify permissions are actually in the role
                    db.session.refresh(gamma_role)
                    has_can_drill = can_drill_pvm and can_drill_pvm in gamma_role.permissions
                    has_can_samples = can_samples_pvm and can_samples_pvm in gamma_role.permissions
                    has_can_read = can_read_dataset_pvm and can_read_dataset_pvm in gamma_role.permissions

                    
                    if has_can_drill and has_can_samples and has_can_read:
                        # Permissions already present - no need to log
                        # logging.info("✅ Gamma role already has all required drill-to-detail permissions")
                        return True
                    else:
                        logging.warning(
                            f"⚠️ Gamma role missing drill permissions: "
                            f"can_drill={has_can_drill}, can_samples={has_can_samples}, can_read={has_can_read}"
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
            # Call original method first to set up default roles
            original_sync_role_definitions()
            
            with app.app_context():
                # 1. Remove all permissions from Public role
                public_role = security_manager.get_public_role()
                if public_role:
                    # Remove all permissions from Public role
                    public_role.permissions = []
                    db.session.commit()
                    logging.info("✅ Removed all permissions from Public role (anonymous users cannot access dashboards/charts)")
                
                # 2. Add drill-to-detail permissions to Gamma role (for guest users)
                # Use dedicated function to ensure permissions are properly added
                add_drill_permissions_to_gamma_role()
        
        # Replace the method
        security_manager.sync_role_definitions = sync_role_definitions_without_public_perms
        logging.info("✅ Overrode sync_role_definitions to remove Public role permissions and add drill permissions to Gamma")
        
        # CRITICAL: Also call add_drill_permissions_to_gamma_role immediately after app initialization
        # This ensures permissions are added even if sync_role_definitions is called elsewhere
        try:
            with app.app_context():
                add_drill_permissions_to_gamma_role()
        except Exception as e:
            logging.warning(f"⚠️ Could not add drill permissions to Gamma during app initialization: {e}", exc_info=True)
            # Don't fail app startup - permissions will be added on next sync_role_definitions call
        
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
            from flask import request
            try:
                # Get request path - Flask's request.path returns PATH_INFO (after DispatcherMiddleware strips /insights)
                # So /insights/api/v1/me/ becomes /api/v1/me/ in Flask's request.path
                request_path = request.path if hasattr(request, 'path') else ''
            except Exception as path_error:
                # If we can't get the path, just skip the hook to be safe
                logging.debug(f"⚠️ Could not get request path in ensure_role_permissions_on_startup: {path_error}")
                return None
            
            # CRITICAL: Skip API endpoints IMMEDIATELY - this prevents any DB operations
            # Flask sees /api/v1/me/ (DispatcherMiddleware strips /insights prefix)
            if (
                not request_path or  # Empty path - skip
                request_path.endswith('/health') or 
                request_path.endswith('/healthcheck') or
                request_path.endswith('/ping') or
                request_path.startswith('/static/') or
                request_path.startswith('/api/') or  # This catches /api/v1/me/ after /insights is stripped
                request_path.startswith('/insights/api/')  # Backup check in case /insights isn't stripped
            ):
                return None
            
            if not getattr(app, '_role_cleanup_done', False):
                try:
                    # CRITICAL: Don't use app.app_context() here - we're already in a request context
                    # Using app.app_context() inside a before_request hook can cause issues
                    # Just use the current request context
                    
                    # 1. Ensure Public role has no permissions
                    public_role = security_manager.get_public_role()
                    if public_role:
                        # Remove all permissions from Public role
                        if public_role.permissions:
                            public_role.permissions = []
                            db.session.commit()
                            logging.info("✅ Cleaned up Public role permissions on startup (removed from DB)")
                        else:
                            # Double-check: ensure no permissions exist in DB
                            # Refresh the role from DB to ensure we have latest state
                            try:
                                db.session.refresh(public_role)
                                if public_role.permissions:
                                    # If permissions still exist, remove them
                                    public_role.permissions = []
                                    db.session.commit()
                                    logging.info("✅ Removed Public role permissions from DB (second check)")
                                else:
                                    logging.debug("✅ Public role already has no permissions in DB")
                            except Exception as refresh_error:
                                # If refresh fails, rollback and continue
                                db.session.rollback()
                                logging.warning(f"⚠️ Could not refresh Public role: {refresh_error}")
                        
                        # 2. Ensure Gamma role has drill-to-detail permissions
                        # Use dedicated function to add permissions if missing
                        try:
                            gamma_role = security_manager.find_role("Gamma")
                            if gamma_role:
                                db.session.refresh(gamma_role)
                                can_drill_pvm = security_manager.find_permission_view_menu("can_drill", "Dashboard")
                                can_samples_pvm = security_manager.find_permission_view_menu("can_samples", "Datasource")
                                
                                has_can_drill = can_drill_pvm and can_drill_pvm in gamma_role.permissions
                                has_can_samples = can_samples_pvm and can_samples_pvm in gamma_role.permissions
                                can_read_pvm = security_manager.find_permission_view_menu("can_read", "Dataset")
                                has_can_read = can_read_pvm and can_read_pvm in gamma_role.permissions if can_read_pvm else False

                                if not has_can_drill or not has_can_samples:
                                    logging.warning(
                                        f"⚠️ Gamma role missing drill permissions on startup: "
                                        f"can_drill={has_can_drill}, can_samples={has_can_samples}, can_read={has_can_read}. "
                                        f"Adding missing permissions..."
                                    )
                                    add_drill_permissions_to_gamma_role()
                            else:
                                logging.warning("⚠️ Gamma role not found during startup check")
                        except Exception as gamma_error:
                            # If Gamma role operations fail, rollback and continue
                            db.session.rollback()
                            logging.warning(f"⚠️ Could not check/update Gamma role permissions: {gamma_error}")
                    
                    app._role_cleanup_done = True
                except Exception as e:
                    # CRITICAL: Always rollback on any exception to prevent session issues
                    try:
                        db.session.rollback()
                    except Exception:
                        pass  # Ignore rollback errors
                    logging.warning(f"⚠️ Could not ensure role permissions on startup: {e}", exc_info=True)
                    # Don't fail the request if cleanup fails - mark as done to prevent retries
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
    "CACHE_DEFAULT_TIMEOUT": 3600,  # 1 hour (reduced from 24 hours for fresher data)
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
DATA_CACHE_CONFIG["CACHE_DEFAULT_TIMEOUT"] = 3*3600  # 3 hour (reduced from 24 hours)

# Explore form data cache - saved explorations
EXPLORE_FORM_DATA_CACHE_CONFIG = CACHE_CONFIG.copy()
EXPLORE_FORM_DATA_CACHE_CONFIG["CACHE_DEFAULT_TIMEOUT"] = 6*3600  # 6 hours (reduced from 24 hours)

# Filter state cache - saved dashboard filters
FILTER_STATE_CACHE_CONFIG = CACHE_CONFIG.copy()
FILTER_STATE_CACHE_CONFIG["CACHE_DEFAULT_TIMEOUT"] = 1800  # 30 minutes (reduced from 24 hours)
FILTER_STATE_CACHE_CONFIG["REFRESH_TIMEOUT_ON_RETRIEVAL"] = True  # Reset timeout when accessed

# ========================
# NATIVE FILTERS OPTIMIZATION
# ========================
# Speed up filter loading with aggressive caching
NATIVE_FILTER_DEFAULT_ROW_LIMIT = 1000  # Limit filter value options
DASHBOARD_NATIVE_FILTERS_SET_OVERFLOW_TO_SCROLLBAR = True  # Better UX for many filters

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
    import warnings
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
    import logging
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
        "heartbeat": 600,  # 10 minutes heartbeat (for RabbitMQ)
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
    
    # Additional workaround for NOSCRIPT errors (Redis-specific)
    # Force kombu to use a fresh connection pool that will load scripts
    # This helps when Redis was restarted and scripts were cleared
    broker_pool_limit = 10  # Limit connection pool size
    
    # Connection timeout settings (important for RabbitMQ)
    # These help prevent timeout errors when connecting to RabbitMQ
    broker_connection_timeout = 30  # 30 seconds timeout for initial connection
    
    # RabbitMQ-specific connection settings
    # These help with unstable connections (e.g., through tunnels, proxies, cloudflared)
    broker_heartbeat = 600  # 10 minutes heartbeat to keep connection alive

    # Task rate limiting and time limits
    task_annotations = {
        "sql_lab.get_sql_results": {
            "rate_limit": "100/s",
        },
        "load_chart_data_into_cache": {
            "rate_limit": "10/s",  # Limit chart data queries
            "soft_time_limit": 600,  # 10 minutes soft timeout
            "time_limit": 660,  # 11 minutes hard timeout
        },
        "load_explore_json_into_cache": {
            "rate_limit": "10/s",  # Limit explore queries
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
# HOW TO START CELERY WORKERS
# ========================
# Celery workers must be running separately from the web server for async queries to work.
#
# Option 1: Manual start (development/testing)
#   celery --app=superset.tasks.celery_app:app worker --pool=prefork -O fair -c 4
#
# Option 2: Using Docker Compose
#   Add a celery-worker service to your docker-compose.yml:
#     celery-worker:
#       image: your-superset-image
#       command: celery --app=superset.tasks.celery_app:app worker --pool=prefork -O fair -c 4
#       environment:
#         - SUPERSET_CONFIG_PATH=/app/custom_superset_config.py
#         - REDIS_HOST=redis
#         - REDIS_PORT=6379
#
# Option 3: Using Kubernetes
#   Deploy a separate Deployment for Celery workers with:
#     command: ["celery", "--app=superset.tasks.celery_app:app", "worker", "--pool=prefork", "-O", "fair", "-c", "4"]
#
# Option 4: Using systemd (production)
#   Create /etc/systemd/system/superset-celery-worker.service:
#     [Unit]
#     Description=Superset Celery Worker
#     After=network.target redis.service
#
#     [Service]
#     Type=forking
#     User=superset
#     WorkingDirectory=/app
#     ExecStart=/path/to/venv/bin/celery --app=superset.tasks.celery_app:app worker --pool=prefork -O fair -c 4
#     Restart=always
#
#     [Install]
#     WantedBy=multi-user.target
#
# Then: systemctl enable superset-celery-worker && systemctl start superset-celery-worker
#
# NOTE: Both web server and workers MUST use the same config file and Redis instance!

# ========================
# CACHE CONFIGURATION - REMOVED DUPLICATES
# ========================
# NOTE: CACHE_CONFIG, DATA_CACHE_CONFIG, FILTER_STATE_CACHE_CONFIG, and EXPLORE_FORM_DATA_CACHE_CONFIG
# are already defined above with optimized timeouts (lines 1026-1058).
# The duplicate definitions here have been removed to avoid confusion.

# ========================
# CHART DATA PERFORMANCE - OPTIMIZED
# ========================
# Reduced chart data caching for fresher data
CHART_DATA_CACHE_TIMEOUT = 3*3600     # Chart data cache for 3 hour (reduced from 24 hours)
RESULTS_BACKEND_TIMEOUT = 2400      # Results backend timeout (40 minutes)

# ========================
# SQL LAB RESULTS BACKEND (for async query results storage)
# ========================
# This is used to store SQL Lab query results when using async execution
# CRITICAL: This is separate from Celery's result_backend
# KVRocks works fine for this as it only needs simple key-value operations (no Lua scripts)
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

# NOTE: EXPLORE_FORM_DATA_CACHE_CONFIG is already defined above with optimized timeout (2 hours)
# Duplicate definition removed to avoid confusion

# Additional caching for faster dashboard loads - OPTIMIZED
THUMBNAIL_CACHE_CONFIG = {
    "CACHE_TYPE": "RedisCache",
    "CACHE_DEFAULT_TIMEOUT": 3*7200,  # 2*3 hours for thumbnails (reduced from 24 hours)
    "CACHE_KEY_PREFIX": "thumbnail_",
    "CACHE_REDIS_HOST": REDIS_HOST,
    "CACHE_REDIS_PORT": REDIS_PORT,
    "CACHE_REDIS_DB": "1",
}

# Metadata cache for faster loads - OPTIMIZED
METADATA_CACHE_CONFIG = {
    "CACHE_TYPE": "RedisCache",
    "CACHE_DEFAULT_TIMEOUT": 3*7200,  # 2 hours for metadata (reduced from 24 hours)
    "CACHE_KEY_PREFIX": "metadata_",
    "CACHE_REDIS_HOST": REDIS_HOST,
    "CACHE_REDIS_PORT": REDIS_PORT,
    "CACHE_REDIS_DB": "1",
}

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
    "ALERT_REPORTS": True,  # Disable email alerts in iframe
    
    # UI features (disabled for cleaner embedded iframe)
    "DISABLE_SHARE_CHART": True,   # Hide share buttons in embedded
    "DISABLE_EDIT_CHART": True,    # Hide edit chart in embedded
    "THUMBNAILS": True,            # Keep thumbnails for dashboard preview
    "OMNIBAR": True,               # Keep omnibar for search
    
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

# If WebSocket server is not available, the frontend will automatically fall back to polling
# This is normal and expected if you haven't started the superset-websocket server

# WebSocket URL - CRITICAL: Must include /insights prefix if WebSocket server is behind same proxy
# For production: Use wss:// with your domain
# For local dev: Use ws:// with localhost (NOT 127.0.0.1) to ensure cookies are sent
# Cookies set from localhost won't be sent to 127.0.0.1 (different origin)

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
    r"https?://([a-zA-Z0-9-]+\.)*314ecorp\.tech(:?\d+)?$",   # Match 314ecorp.tech and ALL subdomains (*.314ecorp.tech)
    r"http://localhost(:?\d+)?$",                             # Match localhost with optional port
]

CORS_OPTIONS = {
    "allow_headers": "*",  # Flask-CORS accepts "*" as string for all headers
    "expose_headers": "*", 
    "origins": CORS_ORIGINS,  # Use list with regex patterns - Flask-CORS supports this natively
    "supports_credentials": True,
    "methods": ["GET", "POST", "OPTIONS", "PUT", "DELETE", "PATCH"],
    "max_age": 6000,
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

# Custom drill-to-detail modal configuration
DRILL_TO_DETAIL_MODAL_CONFIG = {
    "max_rows": 1000,
    "enable_download": True,
    "enable_export": True,
    "show_sql": False,  # Hide SQL in iframe for security
}

# Disable Talisman for iframe embedding
TALISMAN_ENABLED = False

# Disable Content Security Policy warning
CONTENT_SECURITY_POLICY_WARNING = False

# ========================
# AUTH & SECURITY
# ========================
# Get SECRET_KEY from environment variable - use as-is from user's config
SECRET_KEY = os.getenv("SECRET_KEY")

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
import base64
import logging
from typing import Any, Optional

from sqlalchemy import TypeDecorator

from superset.utils.encrypt import AbstractEncryptedFieldAdapter, EncryptedType

_encryption_logger = logging.getLogger(__name__)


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
                import base64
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
                _encryption_logger.info(
                    f"Detected base64-encoded key - decoded to {len(decoded_bytes)} bytes, "
                    f"converted to latin1 string (preserves all bytes)"
                )
            except Exception as e:
                # Not valid base64, use as regular string
                _encryption_logger.warning(
                    f"Key looks like base64 but decode failed: {e}, using as-is"
                )
                decryption_key = raw_key
        
        # Log key info for debugging (without exposing full key)
        key_source = (
            "PRODUCTION_SECRET_KEY"
            if production_key
            else "SECRET_KEY"
            if secret_key
            else "SUPERSET_SECRET_KEY"
        )
        _encryption_logger.info(
            f"Using {key_source} for decryption "
            f"(length={len(decryption_key)}, "
            f"format={'base64' if is_base64 else 'string'}, "
            f"first_char={decryption_key[0] if decryption_key else 'N/A'}, "
            f"last_char={decryption_key[-1] if decryption_key else 'N/A'})"
        )
        
        # Use MultiKeyEncryptedType which tries multiple key formats
        # This handles cases where the database was encrypted with:
        # - Base64 string as-is
        # - Base64 string decoded to bytes (latin1)
        # - Raw string key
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
# Must use the same Redis host/port as other Redis configurations
# KVRocks works for this but has limitations:
# - KVRocks supports Redis Streams (xadd, xrange) - ✅ Works
# - KVRocks does NOT support MAXLEN in XADD - ❌ Not supported
#   Streams will grow unbounded (acceptable for async query events)
# - KVRocks does NOT support Lua scripts - ✅ Not needed for streams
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
GUEST_TOKEN_JWT_AUDIENCE = os.getenv("GUEST_TOKEN_JWT_AUDIENCE", WEBDRIVER_BASEURL)

FAB_ADD_SECURITY_VIEWS = True  # Required for Flask-AppBuilder security views
SUPERSET_LOG_VIEW = True  # Required for Superset log viewing endpoint
# Frontend configuration - ensure the frontend knows about URL prefix
def bootstrap_overrides(bootstrap_data):
    """
    Add URL prefix information to bootstrap data.
    This function modifies the data that becomes bootstrapData.common.conf in the frontend.
    """
    from flask import request, has_request_context
    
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
        request_host = request.host
        request_scheme = request.scheme
        
        # Extract domain from request host (remove port if present)
        if ":" in request_host:
            domain = request_host.split(":")[0]
        else:
            domain = request_host
        
        # Determine protocol: wss for https, ws for http
        protocol = "wss" if request_scheme == "https" else "ws"
        
        # Debug log removed - uncomment for troubleshooting WebSocket URL detection
        # print(f"🌐 Detected request domain: {domain}, scheme: {request_scheme}, protocol: {protocol}")
    
    # Fallback to environment variable if no request context
    if not domain:
        domain = os.getenv("SUPERSET_WEBSERVER_DOMAIN")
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
            # No explicit port or default 8080 - use same port as main app (or no port if behind proxy)
            # In production behind reverse proxy, WebSocket runs on same port as Flask app
            # CRITICAL: For WebSocket behind reverse proxy, don't include port (proxy handles it)
            # The WebSocket server should be accessible on the same domain/port as the main app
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
    
    # Debug logs removed - uncomment for troubleshooting bootstrap configuration
    # print("🔧 Bootstrap overrides applied (becomes bootstrapData.common.conf):")
    # print(f"   APPLICATION_ROOT: {bootstrap_data['conf'].get('APPLICATION_ROOT')}")
    # print(f"   SERVER_ROOT: {bootstrap_data['conf'].get('SERVER_ROOT')}")
    # print(f"   STATIC_ASSETS_BASE_URL: {bootstrap_data['conf'].get('STATIC_ASSETS_BASE_URL')}")
    # print(f"   GLOBAL_ASYNC_QUERIES_WEBSOCKET_URL: {bootstrap_data['conf'].get('GLOBAL_ASYNC_QUERIES_WEBSOCKET_URL')}")
    # print(f"   GLOBAL_ASYNC_QUERIES_TIMEOUT_MS: {GLOBAL_ASYNC_QUERIES_TIMEOUT_MS}")
    # print(f"   GLOBAL_ASYNC_QUERIES_NO_ACTIVITY_TIMEOUT_MS: {GLOBAL_ASYNC_QUERIES_NO_ACTIVITY_TIMEOUT_MS}")
    
    return bootstrap_data

COMMON_BOOTSTRAP_OVERRIDES_FUNC = bootstrap_overrides

# Guest token configuration for iframe
# Using Gamma role for embedded dashboards
# Note: Gamma role has limited permissions but works for embedded dashboards
GUEST_ROLE_NAME = "Gamma"
GUEST_TOKEN_JWT_SECRET = SECRET_KEY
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
PUBLIC_ROLE_LIKE = "Gamma"  # Copy Gamma permissions structure, but they will be removed by override
# CRITICAL: The sync_role_definitions override will remove all permissions from Public role
# This ensures anonymous users cannot access dashboards/charts without login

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

# Accept any domain under okjeeves.tech
# This allows the app to work with multiple subdomains like test7.okjeeves.tech, insights.okjeeves.tech, etc.
# NOTE: This is used for redirect domain preservation, NOT for domain sharding
# Domain sharding is disabled by default, so the frontend will use window.location.hostname directly
# CRITICAL: Use parent domain, not specific subdomain, to allow all subdomains
SUPERSET_WEBSERVER_DOMAINS = {"okjeeves.tech"}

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

# Suppress parsedatetime DEBUG logs (date/time parsing library used for time range filters)
# These logs are verbose and not useful for production
logging.getLogger("parsedatetime").setLevel(logging.WARNING)  # Suppress DEBUG logs from parsedatetime

# Suppress Selenium/WebDriver errors in Celery logs (thumbnail generation)
# These errors occur when Firefox/geckodriver is not available in the container
# They don't affect async queries functionality - thumbnails are optional
logging.getLogger("selenium").setLevel(logging.ERROR)  # Only show ERROR, suppress WARNING
logging.getLogger("superset.utils.webdriver").setLevel(logging.ERROR)  # Suppress WebDriver warnings
logging.getLogger("superset.utils.screenshots").setLevel(logging.ERROR)  # Suppress screenshot warnings
logging.getLogger("superset.tasks.thumbnails").setLevel(logging.ERROR)  # Suppress thumbnail task warnings
