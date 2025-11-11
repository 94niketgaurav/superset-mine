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

def simple_app(environ, start_response):
    """Simple app for root path - redirects ALL Superset requests to /insights"""
    path = environ.get('PATH_INFO', '')
    method = environ.get('REQUEST_METHOD', 'GET')
    
    # List of paths that should be redirected to /insights
    # IMPORTANT: Include /static/ for assets!
    superset_paths = [
        '/static/', '/api/', '/users/', '/roles/', '/logmodelview/', 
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
        print(f'📍 Redirecting: {path} → {new_location}')
        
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
    
    # Root path shows Superset info
    response = Response(
        'Superset is running at <a href="/insights/">/insights/</a>', 
        status=200, 
        content_type='text/html'
    )
    return response(environ, start_response)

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

# Static URL path is configured in config file - don't override here

# Configure Flask to work properly behind reverse proxy
# CRITICAL: Also handle X-Forwarded-Prefix for Cloudflare/proxy that strips /insights
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)

# APPLICATION_ROOT is already set in custom_superset_config.py
# No need to override here as it would conflict

# Configure static assets to be served efficiently
# Since we're using DispatcherMiddleware, static files should be served directly
static_files = {}
if hasattr(app, 'static_folder') and app.static_folder:
    static_files['/static'] = app.static_folder

# Add additional static file paths for webpack assets
import os
if os.path.exists('superset/static'):
    static_files['/static'] = os.path.abspath('superset/static')

# Wrap app with static file middleware for better performance
if static_files:
    app = SharedDataMiddleware(app, static_files, cache=True, cache_timeout=3600)

# Custom WSGI middleware that ENSURES /insights prefix is ALWAYS preserved
class InsightsRedirectMiddleware:
    def __init__(self, app):
        self.app = app
    
    def __call__(self, environ, start_response):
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
        
        # CRITICAL: Force SCRIPT_NAME to /insights so Flask knows the prefix
        # This is the key fix for Cloudflare routing issues
        environ['SCRIPT_NAME'] = '/insights'
        environ['PATH_INFO'] = environ.get('PATH_INFO', '/')
        
        # If PATH_INFO starts with /insights, strip it (DispatcherMiddleware already handled it)
        if environ['PATH_INFO'].startswith('/insights'):
            environ['PATH_INFO'] = environ['PATH_INFO'][9:]  # Remove '/insights'
            if not environ['PATH_INFO']:
                environ['PATH_INFO'] = '/'
        
        # Ensure HTTP_HOST is set for proper URL generation
        if not environ.get('HTTP_HOST'):
            environ['HTTP_HOST'] = environ.get('HTTP_X_FORWARDED_HOST', 'localhost:8088')
        
        return self.app(environ, custom_start_response)

# ENABLE the redirect middleware to fix Cloudflare routing issues
# This ensures /insights prefix is ALWAYS preserved in redirects
app = InsightsRedirectMiddleware(app)

# Simple root app without redirect middleware to avoid 307 redirects

# Wrap with URL prefix middleware  
application = DispatcherMiddleware(simple_app, {'/insights': app})

if __name__ == '__main__':
    from werkzeug.serving import run_simple
    print("🚀 Starting Superset server at http://localhost:8088/insights/")
    print("Press Ctrl+C to stop")
    run_simple('0.0.0.0', 8088, application, use_reloader=False, use_debugger=False)
