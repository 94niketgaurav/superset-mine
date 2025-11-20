import os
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

def create_simple_app(flask_app):
    """Create a simple app that redirects requests to /insights"""
    def simple_app(environ, start_response):
        path = environ.get('PATH_INFO', '')
        method = environ.get('REQUEST_METHOD', 'GET')
        
        # DEBUG: Log ALL requests to see if they're reaching WSGI
        print(f'🌐 simple_app received: {method} {path}')
        
        # Note: Static files starting with /static/ are handled by SharedDataMiddleware
        # at the application level (wrapping the entire application).
        # Requests to /static/... will be served directly without redirect.
        
        # List of paths that should be redirected to /insights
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
            print(f'📍 REDIRECTING: {path} → {new_location}')
            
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
        print(f'⚠️  No redirect rule for: {path}')
        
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
        print(f"🔧 Applying FLASK_APP_MUTATOR from {superset_config_module}")
        app = config_module.FLASK_APP_MUTATOR(app)
    else:
        print(f"⚠️  FLASK_APP_MUTATOR not found in {superset_config_module}")
except ImportError as e:
    print(f"❌ Could not import {superset_config_module}: {e}")

app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)

static_folder_path = None
if hasattr(app, 'static_folder') and app.static_folder:
    static_folder_path = app.static_folder
elif os.path.exists('superset/static'):
    static_folder_path = os.path.abspath('superset/static')


if static_folder_path:
    # First wrap with SharedDataMiddleware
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
            print(f"🔧 Fixed /static/insights/static/ in PATH_INFO: {path} → {new_path}")
        
        # Fix double /static/static/ in path
        if '/static/static/' in path:
            new_path = path.replace('/static/static/', '/static/')
            environ['PATH_INFO'] = new_path
            print(f"🔧 Fixed double static in PATH_INFO: {path} → {new_path}")
        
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
        
        # DEBUG: Log request details for production debugging
        # Only log for important paths to reduce noise
        if '/superset/' in path or '/explore/' in path or '/api/' in path or path == '/welcome/' or path.endswith('/welcome/'):
            import logging
            logger = logging.getLogger(__name__)
            logger.info(
                f"🔍 InsightsRedirectMiddleware: {request_method} {path} "
                f"(SCRIPT_NAME={script_name}, HTTP_HOST={http_host}, "
                f"HTTP_X_FORWARDED_HOST={x_forwarded_host})"
            )
        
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
        # DispatcherMiddleware should set this, but we ensure it's set here as fallback
        # Flask uses SCRIPT_NAME + PATH_INFO to match routes
        if not environ.get('SCRIPT_NAME'):
            environ['SCRIPT_NAME'] = '/insights'
        
        if not environ.get('HTTP_HOST'):
            environ['HTTP_HOST'] = environ.get('HTTP_X_FORWARDED_HOST', 'localhost:8088')
        
        # DEBUG: Log route matching attempt for production debugging
        if '/superset/' in path or path.endswith('/welcome/'):
            import logging
            logger = logging.getLogger(__name__)
            logger.debug(
                f"🔍 Attempting route match: PATH_INFO={path}, SCRIPT_NAME={environ.get('SCRIPT_NAME')}"
            )
        
        return self.app(environ, custom_start_response)

# ENABLE the redirect middleware to fix Cloudflare routing issues
# This ensures /insights prefix is ALWAYS preserved in redirects
app = InsightsRedirectMiddleware(app)

# Simple root app without redirect middleware to avoid 307 redirects

# Create simple_app that redirects requests to /insights
simple_app = create_simple_app(app)

# Wrap with URL prefix middleware  
# This routes /insights/* requests to the Flask app, and other requests to simple_app
# DispatcherMiddleware automatically sets SCRIPT_NAME='/insights' and strips /insights from PATH_INFO
# For example: /insights/superset/welcome/ → PATH_INFO='/superset/welcome/', SCRIPT_NAME='/insights'
application = DispatcherMiddleware(simple_app, {'/insights': app})

if static_folder_path:
    # CRITICAL: Handle static files BEFORE DispatcherMiddleware routes them
    # This ensures /insights/static/... requests are served directly
    # Create SharedDataMiddleware once and reuse it
    static_middleware = SharedDataMiddleware(
        lambda e, s: None,  # Dummy app - we only need file serving
        {'/static': static_folder_path},
        cache=True,
        cache_timeout=3600
    )
    
    original_application = application
    
    def serve_static_files(environ, start_response):
        """Serve static files for both /static/... and /insights/static/... paths"""
        path = environ.get('PATH_INFO', '')
        
        # Handle /insights/static/... requests directly
        if path.startswith('/insights/static/'):
            # Strip /insights prefix for SharedDataMiddleware
            new_path = path.replace('/insights/static/', '/static/', 1)
            environ['PATH_INFO'] = new_path
            return static_middleware(environ, start_response)
        
        # Handle /static/... requests (fallback for direct static requests)
        if path.startswith('/static/'):
            return static_middleware(environ, start_response)
        
        # Fix /static/insights/static/... → /insights/static/...
        if path.startswith('/static/insights/static/'):
            new_path = path.replace('/static/insights/static/', '/insights/static/')
            environ['PATH_INFO'] = new_path
            # Recursively call this function to handle the corrected path
            return serve_static_files(environ, start_response)
        
        # Fix double /static/static/ in path
        if '/static/static/' in path:
            new_path = path.replace('/static/static/', '/static/')
            environ['PATH_INFO'] = new_path
            # Recursively call this function to handle the corrected path
            return serve_static_files(environ, start_response)
        
        # Pass through to DispatcherMiddleware for non-static requests
        return original_application(environ, start_response)
    
    application = serve_static_files

if __name__ == '__main__':
    from werkzeug.serving import run_simple
    print("🚀 Starting Superset server at http://localhost:8088/insights/")
    print("Press Ctrl+C to stop")
    run_simple('0.0.0.0', 8088, application, use_reloader=False, use_debugger=False)
