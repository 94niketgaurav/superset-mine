import os
import logging
from superset.app import create_app

# Set SUPERSET_CONFIG environment variable for backward compatibility
os.environ['SUPERSET_CONFIG'] = 'custom_superset_config'

# Explicitly pass the superset config module (following test_app.py pattern)
superset_config_module = os.environ.get('SUPERSET_CONFIG', 'custom_superset_config')
from werkzeug.middleware.dispatcher import DispatcherMiddleware
from werkzeug.wrappers import Response
from werkzeug.middleware.proxy_fix import ProxyFix
try:
    from werkzeug.wsgi import SharedDataMiddleware
except ImportError:
    from werkzeug.middleware.shared_data import SharedDataMiddleware

# Set up logger for WSGI layer
logger = logging.getLogger(__name__)
logger.setLevel(logging.WARNING)  # Log warnings and errors

def create_simple_app(flask_app):
    """Create a simple app that redirects requests to /insights"""
    def simple_app(environ, start_response):
        path = environ.get('PATH_INFO', '')
        method = environ.get('REQUEST_METHOD', 'GET')
        
        # CRITICAL: OPTIONS requests (CORS preflight) must NOT be redirected
        # Browsers don't allow redirects on preflight requests
        # Let Flask-CORS handle OPTIONS requests directly
        if method == 'OPTIONS':
            # Pass OPTIONS requests directly to Flask app (Flask-CORS will handle them)
            return flask_app(environ, start_response)
        
        # DEBUG: Log requests with malformed URLs to trace root cause
        # Only log if path contains malformed patterns to reduce noise
        if '/https://' in path or '/http://' in path or '/https//' in path or '/http//' in path:
            logger.error(f'🌐 [simple_app] Received request with malformed URL: {method} {path}')
            logger.error(f'    HTTP_REFERER: {environ.get("HTTP_REFERER", "N/A")}')
            logger.error(f'    HTTP_HOST: {environ.get("HTTP_HOST", "N/A")}')
            logger.error(f'    SCRIPT_NAME: {environ.get("SCRIPT_NAME", "N/A")}')
            logger.error(f'    REQUEST_URI: {environ.get("REQUEST_URI", "N/A")}')
        
        # Note: Static files starting with /static/ are handled by SharedDataMiddleware
        # at the application level (wrapping the entire application).
        # Requests to /static/... will be served directly without redirect.
        
        # CRITICAL: Fix malformed URLs where full URLs are embedded in the path
        # Example: /insights/chart/list/https//testinsights.314ecorp.tech/insights/api/v1/me/
        # Should be: /insights/api/v1/me/
        if '/https://' in path or '/http://' in path or '/https//' in path or '/http//' in path:
            import re
            original_path = path
            
            # LOG: Always log malformed URLs to trace the root cause
            logger.error(f'⚠️  [simple_app] DETECTED malformed URL: {method} {path}')
            logger.error(f'    HTTP_REFERER: {environ.get("HTTP_REFERER", "N/A")}')
            logger.error(f'    HTTP_HOST: {environ.get("HTTP_HOST", "N/A")}')
            logger.error(f'    SCRIPT_NAME: {environ.get("SCRIPT_NAME", "N/A")}')
            
            # Try to extract the actual API path from the malformed URL
            # Look for patterns like /https://domain/path or /https//domain/path
            # Extract the path portion after the domain
            patterns = [
                r'/https://[^/]+(/insights/[^?]*?)(?:\?|$)',
                r'/http://[^/]+(/insights/[^?]*?)(?:\?|$)',
                r'/https//[^/]+(/insights/[^?]*?)(?:\?|$)',
                r'/http//[^/]+(/insights/[^?]*?)(?:\?|$)',
            ]
            
            fixed_path = None
            for pattern in patterns:
                match = re.search(pattern, path)
                if match:
                    fixed_path = match.group(1)
                    logger.warning(f'    ✅ Fixed using pattern: {original_path} → {fixed_path}')
                    break
            
            # If we found a fixed path, use it
            if fixed_path:
                path = fixed_path
                environ['PATH_INFO'] = path
            else:
                # If pattern matching failed, try to find /insights/api/ in the path and extract from there
                api_index = path.find('/insights/api/')
                if api_index >= 0:
                    fixed_path = path[api_index:]
                    # Remove query string if present (it will be in QUERY_STRING)
                    if '?' in fixed_path:
                        fixed_path = fixed_path.split('?')[0]
                    path = fixed_path
                    environ['PATH_INFO'] = path
                    logger.warning(f'    ✅ Fixed by finding /insights/api/: {original_path} → {path}')
                else:
                    # Last resort: try to find /api/ as fallback
                    fallback_index = path.find('/api/')
                    if fallback_index >= 0:
                        fixed_path = path[fallback_index:]
                        if '?' in fixed_path:
                            fixed_path = fixed_path.split('?')[0]
                        path = fixed_path
                        environ['PATH_INFO'] = path
                        logger.warning(f'    ✅ Fixed by finding /api/ (fallback): {original_path} → {path}')
                    else:
                        # Failed to fix - log error
                        logger.error(f'❌ [simple_app] ERROR: Could not fix malformed URL: {original_path}')
                        logger.error(f'    REQUEST_METHOD: {method}')
                        logger.error(f'    HTTP_REFERER: {environ.get("HTTP_REFERER", "N/A")}')
                        logger.error(f'    HTTP_HOST: {environ.get("HTTP_HOST", "N/A")}')
        
        # CRITICAL: Don't redirect paths that already start with /insights
        # These should be handled by DispatcherMiddleware, not simple_app
        # But if they somehow reach simple_app, we need to strip /insights prefix before calling Flask
        if path.startswith('/insights'):
            # This shouldn't happen - DispatcherMiddleware should route /insights/* to Flask app
            # But if it does, we need to strip /insights prefix and set SCRIPT_NAME correctly
            logger.warning(f'⚠️  [simple_app] Received /insights path (should be handled by DispatcherMiddleware): {method} {path}')
            logger.warning(f'    Query string: {environ.get("QUERY_STRING", "")}')
            logger.warning(f'    HTTP_HOST: {environ.get("HTTP_HOST", "N/A")}')
            logger.warning(f'    X-Forwarded-Host: {environ.get("HTTP_X_FORWARDED_HOST", "N/A")}')
            
            # CRITICAL: Strip /insights prefix and set SCRIPT_NAME (like DispatcherMiddleware does)
            new_path = path[9:]  # Remove '/insights' prefix (9 chars)
            if not new_path.startswith('/'):
                new_path = '/' + new_path
            environ['SCRIPT_NAME'] = '/insights'
            environ['PATH_INFO'] = new_path
            logger.warning(f'    Fixed PATH_INFO: {path} → {new_path}, SCRIPT_NAME=/insights')
            return flask_app(environ, start_response)
        
        # List of paths that should be redirected to /insights
        # NOTE: These paths should NOT start with /insights (already handled above)
        superset_paths = [
            '/api/', '/users/', '/roles/', '/logmodelview/', 
            '/rowlevelsecurity/', '/superset/', '/dashboard/', '/explore/', 
            '/login', '/logout', '/sqllab/', '/tableschemamodelview/', 
            '/datasourcemodelview/', '/databaseview/', '/chartmodelview/',
            '/dashboardmodelview/', '/savedqueryview/', '/csstemplatemodelview/',
            '/datasource/', '/embedded/', '/health', '/healthcheck', '/ping',
            '/lang/', '/menu/', '/favstar/', '/welcome/', '/profile/',
            '/appbuilder/'  # Flask-AppBuilder static assets
        ]
        
        # Check if this path should be redirected
        should_redirect = any(path.startswith(sp) for sp in superset_paths)
        
        if should_redirect:
            new_location = '/insights' + path
            query_string = environ.get('QUERY_STRING', '')
            if query_string:
                new_location += '?' + query_string
            
            # Log the redirect for debugging Cloudflare issues
            logger.debug(f'📍 [simple_app] REDIRECTING: {method} {path} → {new_location}')
            logger.debug(f'    HTTP_HOST: {environ.get("HTTP_HOST", "N/A")}')
            logger.debug(f'    X-Forwarded-Host: {environ.get("HTTP_X_FORWARDED_HOST", "N/A")}')
            logger.debug(f'    Query string: {query_string}')
            
            # For POST/PUT/PATCH requests, use 307 to preserve method
            if method in ['POST', 'PUT', 'PATCH', 'DELETE']:
                status = 307
            else:
                status = 302
            
            response = Response(
                status=status,
                headers=[('Location', new_location)]
            )
            return response(environ, start_response)
        
        # Root path should redirect to /insights/
        if path == '/' or path == '':
            response = Response(
                status=302,
                headers=[('Location', '/insights/')]
            )
            return response(environ, start_response)
        
        # Log requests that DON'T match
        logger.debug(f'⚠️  No redirect rule for: {path}')
        
        # Root path shows Superset info (for unmatched paths that aren't root)
        response = Response(
            'Superset is running at <a href="/insights/">/insights/</a>', 
            status=200, 
            content_type='text/html'
        )
        return response(environ, start_response)
    
    return simple_app

# Create Superset application with explicit config module (following test_app.py pattern)
app = create_app(superset_config_module=superset_config_module)

# Apply FLASK_APP_MUTATOR if it exists in the config
try:
    config_module = __import__(superset_config_module)
    if hasattr(config_module, 'FLASK_APP_MUTATOR'):
        logger.info(f"🔧 Applying FLASK_APP_MUTATOR from {superset_config_module}")
        app = config_module.FLASK_APP_MUTATOR(app)
    else:
        logger.warning(f"⚠️  FLASK_APP_MUTATOR not found in {superset_config_module}")
except ImportError as e:
    logger.error(f"❌ Could not import {superset_config_module}: {e}")

# ProxyFix is already applied by Superset's initialization if ENABLE_PROXY_FIX is True
# Superset's configure_middlewares() applies ProxyFix using PROXY_FIX_CONFIG from our config
# So we don't need to apply it again here - Superset handles it automatically
# We just verify that it's configured correctly
if app.config.get("ENABLE_PROXY_FIX", True):
    proxy_fix_config = app.config.get("PROXY_FIX_CONFIG", {})
    logger.info(f"✅ ProxyFix is enabled via Superset initialization with config: {proxy_fix_config}")
else:
    logger.warning("⚠️  ProxyFix is not enabled - reverse proxy headers may not be respected")

static_folder_path = None
if hasattr(app, 'static_folder') and app.static_folder:
    static_folder_path = app.static_folder
elif os.path.exists('superset/static'):
    static_folder_path = os.path.abspath('superset/static')


if static_folder_path:
    # First wrap with SharedDataMiddleware
    # Note: This handles /static/... paths that come through Flask app
    # The serve_static_files wrapper handles /insights/static/... paths with better caching
    app = SharedDataMiddleware(app, {'/static': static_folder_path}, cache=True, cache_timeout=3600)
    
    # Then wrap with double static fix (this runs after SharedDataMiddleware, fixing PATH_INFO)
    original_app = app
    def fix_double_static_in_app(environ, start_response):
        """Fix /static/insights/static/... and /static/static/... in PATH_INFO before serving"""
        path = environ.get('PATH_INFO', '')
        
        # Fix /static/insights/static/... → /insights/static/...
        # This happens when templates generate /insights/static/... but something adds /static/ at the beginning
        if path.startswith('/static/insights/static/'):
            new_path = path.replace('/static/insights/static/', '/insights/static/')
            environ['PATH_INFO'] = new_path
            logger.debug(f"🔧 Fixed /static/insights/static/ in PATH_INFO: {path} → {new_path}")
        
        # Fix double /static/static/ in path
        if '/static/static/' in path:
            new_path = path.replace('/static/static/', '/static/')
            environ['PATH_INFO'] = new_path
            logger.debug(f"🔧 Fixed double static in PATH_INFO: {path} → {new_path}")
        
        # Pass through to SharedDataMiddleware
        return original_app(environ, start_response)
    
    app = fix_double_static_in_app

# Custom WSGI middleware that ENSURES /insights prefix is ALWAYS preserved
class InsightsRedirectMiddleware:
    def __init__(self, app):
        self.app = app
    
    def __call__(self, environ, start_response):
        path = environ.get('PATH_INFO', '')
        script_name = environ.get('SCRIPT_NAME', '')
        request_method = environ.get('REQUEST_METHOD', 'GET')
        http_host = environ.get('HTTP_HOST', 'N/A')
        x_forwarded_host = environ.get('HTTP_X_FORWARDED_HOST', 'N/A')

        if '/superset/' in path or '/explore/' in path or '/api/' in path or path == '/welcome/' or path.endswith('/welcome/'):
            import logging
            logger = logging.getLogger(__name__)
            # logger.info(
            #     f"🔍 InsightsRedirectMiddleware: {request_method} {path} "
            #     f"(SCRIPT_NAME={script_name}, HTTP_HOST={http_host}, "
            #     f"HTTP_X_FORWARDED_HOST={x_forwarded_host})"
            # )
        
        def custom_start_response(status, response_headers, exc_info=None):
            # Fix ALL redirect headers to ALWAYS include /insights prefix
            new_headers = []
            for header_name, header_value in response_headers:
                if header_name.lower() == 'location':
                    # Handle full URLs (http://... or https://...)
                    if header_value.startswith('http://') or header_value.startswith('https://'):
                        # If it's a full URL without /insights, add it
                        if '/insights/' not in header_value and '/insights?' not in header_value and not header_value.endswith('/insights'):
                            # Find the domain part and path part
                            parts = header_value.split('/', 3)  # ['http:', '', 'domain:port', 'path']
                            if len(parts) >= 4:
                                # Reconstruct with /insights prefix
                                header_value = '/'.join(parts[:3]) + '/insights/' + parts[3]
                            elif len(parts) == 3:
                                # Just domain, no path - add /insights
                                header_value = header_value.rstrip('/') + '/insights/'
                        # Fix double prefix
                        header_value = header_value.replace('/insights/insights/', '/insights/')
                    
                    # Handle relative URLs (starting with /)
                    elif header_value.startswith('/'):
                        # ALWAYS ensure /insights prefix for relative URLs
                        if not header_value.startswith('/insights'):
                            # Add /insights prefix
                            header_value = '/insights' + header_value
                        # Fix double prefix
                        header_value = header_value.replace('/insights/insights/', '/insights/')
                    
                new_headers.append((header_name, header_value))
            return start_response(status, new_headers, exc_info)
        
        # CRITICAL: Ensure SCRIPT_NAME is set for Flask route matching
        if not environ.get('SCRIPT_NAME'):
            environ['SCRIPT_NAME'] = '/insights'
        
        if not environ.get('HTTP_HOST'):
            environ['HTTP_HOST'] = environ.get('HTTP_X_FORWARDED_HOST', 'localhost:8088')
        
        # DEBUG: Log route matching attempt for production debugging
        if '/superset/' in path or path.endswith('/welcome/'):
            import logging
            logger = logging.getLogger(__name__)
            # logger.debug(
            #     f"🔍 Attempting route match: PATH_INFO={path}, SCRIPT_NAME={environ.get('SCRIPT_NAME')}"
            # )
        
        return self.app(environ, custom_start_response)

# ENABLE the redirect middleware to fix Cloudflare routing issues
# This ensures /insights prefix is ALWAYS preserved in redirects
app = InsightsRedirectMiddleware(app)

# Simple root app without redirect middleware to avoid 307 redirects

# Create simple_app that redirects requests to /insights
simple_app = create_simple_app(app)

# CRITICAL: Create a wrapper that handles OPTIONS requests BEFORE DispatcherMiddleware
# This ensures OPTIONS requests go directly to Flask app for CORS handling
def cors_aware_dispatcher(default_app, mounts):
    """DispatcherMiddleware wrapper that handles OPTIONS requests directly"""
    dispatcher = DispatcherMiddleware(default_app, mounts)
    
    def wrapped_app(environ, start_response):
        method = environ.get('REQUEST_METHOD', 'GET')
        path = environ.get('PATH_INFO', '')
        origin = environ.get('HTTP_ORIGIN', '')
        
        # CRITICAL: Fix malformed URLs where full URLs are embedded in the path
        # Example: /insights/chart/list/https//testinsights.314ecorp.tech/insights/api/v1/me/
        # Should be: /insights/api/v1/me/
        if '/https://' in path or '/http://' in path or '/https//' in path or '/http//' in path:
            import re
            original_path = path
            
            # LOG: Always log malformed URLs to trace the root cause
            logger.error(f'⚠️  [cors_aware_dispatcher] DETECTED malformed URL: {method} {path}')
            logger.error(f'    HTTP_REFERER: {environ.get("HTTP_REFERER", "N/A")}')
            logger.error(f'    HTTP_HOST: {environ.get("HTTP_HOST", "N/A")}')
            logger.error(f'    SCRIPT_NAME: {environ.get("SCRIPT_NAME", "N/A")}')
            
            # Try to extract the actual API path from the malformed URL
            # Look for patterns like /https://domain/path or /https//domain/path
            # Extract the path portion after the domain
            patterns = [
                r'/https://[^/]+(/insights/[^?]*?)(?:\?|$)',
                r'/http://[^/]+(/insights/[^?]*?)(?:\?|$)',
                r'/https//[^/]+(/insights/[^?]*?)(?:\?|$)',
                r'/http//[^/]+(/insights/[^?]*?)(?:\?|$)',
            ]
            
            fixed_path = None
            for pattern in patterns:
                match = re.search(pattern, path)
                if match:
                    fixed_path = match.group(1)
                    logger.warning(f'    ✅ Fixed using pattern: {original_path} → {fixed_path}')
                    break
            
            # If we found a fixed path, use it
            if fixed_path:
                path = fixed_path
                environ['PATH_INFO'] = path
            else:
                # If pattern matching failed, try to find /insights/api/ in the path and extract from there
                api_index = path.find('/insights/api/')
                if api_index >= 0:
                    fixed_path = path[api_index:]
                    # Query string is preserved in QUERY_STRING env var, so we can strip it from PATH_INFO
                    if '?' in fixed_path:
                        fixed_path = fixed_path.split('?')[0]
                    path = fixed_path
                    environ['PATH_INFO'] = path
                    logger.warning(f'    ✅ Fixed by finding /insights/api/: {original_path} → {path}')
                else:
                    # Last resort: try to find /api/ as fallback
                    fallback_index = path.find('/api/')
                    if fallback_index >= 0:
                        fixed_path = path[fallback_index:]
                        if '?' in fixed_path:
                            fixed_path = fixed_path.split('?')[0]
                        path = fixed_path
                        environ['PATH_INFO'] = path
                        logger.warning(f'    ✅ Fixed by finding /api/ (fallback): {original_path} → {path}')
                    else:
                        # Failed to fix - log error with full context
                        logger.error(f'❌ [cors_aware_dispatcher] ERROR: Could not fix malformed URL: {original_path}')
                        logger.error(f'    REQUEST_METHOD: {method}')
                        logger.error(f'    HTTP_REFERER: {environ.get("HTTP_REFERER", "N/A")}')
                        logger.error(f'    HTTP_HOST: {environ.get("HTTP_HOST", "N/A")}')
                        logger.error(f'    PATH_INFO: {environ.get("PATH_INFO", "N/A")}')
                        logger.error(f'    REQUEST_URI: {environ.get("REQUEST_URI", "N/A")}')
        
        # CRITICAL: OPTIONS requests (CORS preflight) must go directly to Flask app
        # Browsers don't allow redirects on preflight requests
        if method == 'OPTIONS':
            logger.debug(f'🔵 CORS Preflight: {method} {path} from origin: {origin}')
            # If path starts with /insights, route to Flask app directly (bypass DispatcherMiddleware)
            if path.startswith('/insights'):
                # Strip /insights prefix and route to Flask app
                # DispatcherMiddleware would do this, but we do it manually to avoid any redirects
                new_path = path[9:]  # Remove '/insights' prefix (9 chars)
                if not new_path.startswith('/'):
                    new_path = '/' + new_path
                environ['SCRIPT_NAME'] = '/insights'
                environ['PATH_INFO'] = new_path
                logger.debug(f'🔵 Routing OPTIONS to Flask app: {path} → PATH_INFO={new_path}, SCRIPT_NAME=/insights')
                try:
                    return mounts['/insights'](environ, start_response)
                except Exception as e:
                    logger.error(f'❌ Error routing OPTIONS to Flask app: {e}')
                    raise
            # Otherwise, let DispatcherMiddleware handle it (it will route /insights/* correctly)
            logger.debug(f'🔵 Letting DispatcherMiddleware handle OPTIONS: {path}')
            return dispatcher(environ, start_response)
        
        # For non-OPTIONS requests, use normal dispatcher
        return dispatcher(environ, start_response)
    
    return wrapped_app

# Wrap with URL prefix middleware  
# This routes /insights/* requests to the Flask app, and other requests to simple_app
# DispatcherMiddleware automatically sets SCRIPT_NAME='/insights' and strips /insights from PATH_INFO
# For example: /insights/superset/welcome/ → PATH_INFO='/superset/welcome/', SCRIPT_NAME='/insights'
application = cors_aware_dispatcher(simple_app, {'/insights': app})

if static_folder_path:
    # CRITICAL: Handle static files BEFORE DispatcherMiddleware routes them
    # This ensures /insights/static/... requests are served directly
    # Create a proper WSGI app for SharedDataMiddleware (not a dummy)
    def static_app(environ, start_response):
        """Dummy WSGI app that returns 404 - SharedDataMiddleware will handle file serving"""
        start_response('404 Not Found', [('Content-Type', 'text/plain')])
        return [b'File not found']
    
    # Create SharedDataMiddleware with proper app
    # Note: cache_timeout here is for Werkzeug's internal caching, not HTTP cache headers
    # We override HTTP cache headers in cached_start_response for better control
    static_middleware = SharedDataMiddleware(
        static_app,
        {'/static': static_folder_path},
        cache=True,
        cache_timeout=3600  # Werkzeug internal cache timeout (1 hour)
    )
    
    original_application = application
    
    def serve_static_files(environ, start_response):
        """Serve static files for both /static/... and /insights/static/... paths with optimized caching"""
        path = environ.get('PATH_INFO', '')
        original_path = path
        
        # Custom start_response wrapper to add aggressive caching headers
        def cached_start_response(status, headers, exc_info=None):
            # Only add cache headers for successful responses (200 OK)
            if status.startswith('200'):
                import os
                import time
                from datetime import datetime, timedelta
                from email.utils import formatdate
                
                # Calculate max-age (1 year for static assets with content hashes)
                max_age = 31536000  # 1 year in seconds
                
                # Generate ETag from file path + modification time if available
                # This ensures ETag changes when file is updated
                etag = None
                last_modified = None
                
                # Try to get file modification time for better ETag generation
                # Static assets path: /static/... -> static_folder_path/...
                if path.startswith('/static/'):
                    file_path = path[8:]  # Remove '/static/' prefix
                    full_file_path = os.path.join(static_folder_path, file_path.lstrip('/'))
                    
                    if os.path.exists(full_file_path):
                        try:
                            # Get file modification time
                            mtime = os.path.getmtime(full_file_path)
                            last_modified = datetime.fromtimestamp(mtime)
                            
                            # Generate ETag from file path + modification time
                            import hashlib
                            etag_data = f"{original_path}:{mtime}".encode()
                            etag = hashlib.md5(etag_data).hexdigest()
                        except (OSError, ValueError):
                            # Fallback to path-based ETag if we can't get mtime
                            import hashlib
                            etag = hashlib.md5(original_path.encode()).hexdigest()
                
                # Build cache headers
                cache_headers = []
                
                # Cache-Control: public, max-age, immutable
                # 'immutable' tells browsers to never revalidate (for assets with content hashes)
                cache_headers.append(('Cache-Control', f'public, max-age={max_age}, immutable'))
                
                # Expires header: Calculate from current time + max-age
                expires_date = datetime.utcnow() + timedelta(seconds=max_age)
                cache_headers.append(('Expires', formatdate(time.mktime(expires_date.timetuple()), usegmt=True)))
                
                # Last-Modified header: Use file modification time if available
                if last_modified:
                    cache_headers.append(('Last-Modified', formatdate(time.mktime(last_modified.timetuple()), usegmt=True)))
                
                # ETag header: Use generated ETag
                if etag:
                    cache_headers.append(('ETag', f'"{etag}"'))
                
                # Remove any existing cache headers to avoid conflicts
                # Keep other headers like Content-Type, Content-Length, etc.
                filtered_headers = [
                    (name, value) for name, value in headers
                    if name.lower() not in ('cache-control', 'expires', 'etag', 'last-modified')
                ]
                
                # Combine filtered headers with our cache headers
                all_headers = filtered_headers + cache_headers
                return start_response(status, all_headers, exc_info)
            else:
                # For non-200 responses, pass through as-is
                return start_response(status, headers, exc_info)
        
        # Fix /static/insights/static/... → /insights/static/...
        if path.startswith('/static/insights/static/'):
            new_path = path.replace('/static/insights/static/', '/insights/static/', 1)
            environ['PATH_INFO'] = new_path
            path = new_path
        
        # Fix double /static/static/ in path
        if '/static/static/' in path:
            path = path.replace('/static/static/', '/static/', 1)
            environ['PATH_INFO'] = path
        
        # Handle /insights/static/... requests directly
        if path.startswith('/insights/static/'):
            # Strip /insights prefix for SharedDataMiddleware
            # CRITICAL: Preserve SCRIPT_NAME so SharedDataMiddleware can resolve paths correctly
            original_script_name = environ.get('SCRIPT_NAME', '')
            new_path = path.replace('/insights/static/', '/static/', 1)
            environ['PATH_INFO'] = new_path
            # Don't modify SCRIPT_NAME - SharedDataMiddleware handles it
            try:
                return static_middleware(environ, cached_start_response)
            except Exception as e:
                # Log error but don't fail - let it fall through to Flask
                logger.error(f"❌ Error serving static file {original_path}: {e}")
                # Restore original path and pass through
                environ['PATH_INFO'] = original_path
                return original_application(environ, start_response)
        
        # Handle /static/... requests (fallback for direct static requests)
        if path.startswith('/static/'):
            try:
                return static_middleware(environ, cached_start_response)
            except Exception as e:
                # Log error but don't fail - let it fall through to Flask
                logger.error(f"❌ Error serving static file {path}: {e}")
                return original_application(environ, start_response)
        
        # Pass through to DispatcherMiddleware for non-static requests
        return original_application(environ, start_response)
    
    application = serve_static_files

if __name__ == '__main__':
    from werkzeug.serving import run_simple
    logger.info("🚀 Starting Superset server at http://localhost:8088/insights/")
    logger.info("Press Ctrl+C to stop")
    run_simple('0.0.0.0', 8088, application, use_reloader=False, use_debugger=False)
