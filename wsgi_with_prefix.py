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
        
        # Log requests that DON'T match
        print(f'⚠️  No redirect rule for: {path}')
        
        # Root path shows Superset info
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
        # DEBUG: Log requests reaching the middleware
        path = environ.get('PATH_INFO', '')
        print(f'🔍 InsightsRedirectMiddleware received: {path}')
        
        def custom_start_response(status, response_headers, exc_info=None):
            # Fix ALL redirect headers to ALWAYS include /insights prefix
            new_headers = []
            for header_name, header_value in response_headers:
                if header_name.lower() == 'location':
                    original_value = header_value
                    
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
                    
                    # Log ALL redirects for debugging Cloudflare issue
                    if original_value != header_value:
                        print(f'🔧 FIXED redirect: {original_value} → {header_value}')
                    else:
                        print(f'✅ Redirect OK: {header_value}')
                    
                new_headers.append((header_name, header_value))
            return start_response(status, new_headers, exc_info)
        
        # CRITICAL: Set SCRIPT_NAME to /insights so Flask knows the prefix
        # This makes url_for() and all Flask URL generation include /insights
        environ['SCRIPT_NAME'] = '/insights'
        
        # PATH_INFO is already correct (DispatcherMiddleware stripped /insights)
        # DON'T modify PATH_INFO here - just leave it as-is
        
        # Ensure HTTP_HOST is set for proper URL generation
        if not environ.get('HTTP_HOST'):
            environ['HTTP_HOST'] = environ.get('HTTP_X_FORWARDED_HOST', 'localhost:8088')
        
        print(f'   SCRIPT_NAME: {environ["SCRIPT_NAME"]}, PATH_INFO: {environ["PATH_INFO"]}')
        
        return self.app(environ, custom_start_response)

# ENABLE the redirect middleware to fix Cloudflare routing issues
# This ensures /insights prefix is ALWAYS preserved in redirects
app = InsightsRedirectMiddleware(app)

# Simple root app without redirect middleware to avoid 307 redirects

# Create simple_app that redirects requests to /insights
simple_app = create_simple_app(app)

# Wrap with URL prefix middleware  
# This routes /insights/* requests to the Flask app, and other requests to simple_app
application = DispatcherMiddleware(simple_app, {'/insights': app})

if static_folder_path:
    # First wrap with SharedDataMiddleware
    application = SharedDataMiddleware(
        application, 
        {'/static': static_folder_path},
        cache=True, 
        cache_timeout=3600
    )
    
    # Then wrap with double static fix (this runs before SharedDataMiddleware, fixing PATH_INFO)
    original_application = application
    def fix_double_static_at_root(environ, start_response):
        """Fix /static/insights/static/... and /static/static/... patterns at root level"""
        path = environ.get('PATH_INFO', '')
        original_path = path
        
        # Fix /static/insights/static/... → /insights/static/...
        # This happens when templates generate /insights/static/... but something adds /static/ at the beginning
        if path.startswith('/static/insights/static/'):
            new_path = path.replace('/static/insights/static/', '/insights/static/')
            environ['PATH_INFO'] = new_path
            print(f"🔧 Fixed /static/insights/static/ at root: {path} → {new_path}")
            # Redirect to the correct path so DispatcherMiddleware can route it properly
            query_string = environ.get('QUERY_STRING', '')
            new_location = new_path
            if query_string:
                new_location += '?' + query_string
            response = Response(
                status=301,  # Permanent redirect
                headers=[('Location', new_location)]
            )
            return response(environ, start_response)
        
        # Fix double /static/static/ in path (e.g., /insights/static/static/appbuilder/...)
        if '/static/static/' in path:
            new_path = path.replace('/static/static/', '/static/')
            environ['PATH_INFO'] = new_path
            print(f"🔧 Fixed double static at root: {path} → {new_path}")
        
        # Pass through to SharedDataMiddleware
        return original_application(environ, start_response)
    
    application = fix_double_static_at_root

if __name__ == '__main__':
    from werkzeug.serving import run_simple
    print("🚀 Starting Superset server at http://localhost:8088/insights/")
    print("Press Ctrl+C to stop")
    run_simple('0.0.0.0', 8088, application, use_reloader=False, use_debugger=False)
