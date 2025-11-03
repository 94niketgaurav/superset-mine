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
    """Simple app for root path - redirects all Superset requests to /insights"""
    path = environ.get('PATH_INFO', '')
    method = environ.get('REQUEST_METHOD', 'GET')
    
    # List of paths that should be redirected to /insights
    superset_paths = [
        '/static/', '/api/', '/users/', '/roles/', '/logmodelview/', 
        '/rowlevelsecurity/', '/superset/', '/dashboard/', '/explore/', 
        '/login', '/logout', '/sqllab/', '/tableschemamodelview/', 
        '/datasourcemodelview/', '/databaseview/', '/chartmodelview/',
        '/dashboardmodelview/', '/savedqueryview/', '/csstemplatemodelview/',
        '/datasource/'  # Add datasource endpoint for drill-to-detail samples
    ]
    
    # Check if this path should be redirected
    should_redirect = any(path.startswith(sp) for sp in superset_paths)
    
    if should_redirect:
        new_location = '/insights' + path
        query_string = environ.get('QUERY_STRING', '')
        if query_string:
            new_location += '?' + query_string
        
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
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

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

# Custom WSGI middleware that fixes redirect URLs to include /insights prefix
class InsightsRedirectMiddleware:
    def __init__(self, app):
        self.app = app
    
    def __call__(self, environ, start_response):
        def custom_start_response(status, response_headers, exc_info=None):
            # Fix redirect headers to include /insights prefix
            new_headers = []
            for header_name, header_value in response_headers:
                if header_name.lower() == 'location':
                    # Handle different types of URLs more carefully
                    if header_value.startswith('http://') or header_value.startswith('https://'):
                        # Full URLs - check for localhost and add prefix if needed
                        if '://localhost:8088/' in header_value or '://127.0.0.1:8088/' in header_value:
                            if '/insights/' not in header_value:
                                header_value = header_value.replace('://localhost:8088/', '://localhost:8088/insights/')
                                header_value = header_value.replace('://127.0.0.1:8088/', '://127.0.0.1:8088/insights/')
                            # Fix double prefix in full URLs
                            header_value = header_value.replace('/insights/insights/', '/insights/')
                    elif header_value.startswith('/'):
                        # Relative URLs - be more selective about when to add prefix
                        if not header_value.startswith('/insights') and not header_value.startswith('/api/') and not header_value.startswith('/static/'):
                            # Only add prefix to Superset application paths
                            if any(path in header_value for path in ['/superset/', '/dashboard/', '/explore/', '/login', '/logout']):
                                header_value = '/insights' + header_value
                        # Fix any double prefix issues
                        elif header_value.startswith('/insights/insights'):
                            header_value = header_value.replace('/insights/insights', '/insights', 1)
                new_headers.append((header_name, header_value))
            return start_response(status, new_headers, exc_info)
        
        # Critical: Set SCRIPT_NAME for Flask URL generation
        # PATH_INFO already has /insights stripped by DispatcherMiddleware
        environ['SCRIPT_NAME'] = ''
        
        # Ensure HTTP_HOST is set for proper URL generation
        if not environ.get('HTTP_HOST'):
            environ['HTTP_HOST'] = 'localhost:8088'
        
        return self.app(environ, custom_start_response)

# Skip custom redirect middleware since Flask APPLICATION_ROOT handles URL generation
# app = InsightsRedirectMiddleware(app)

# Simple root app without redirect middleware to avoid 307 redirects

# Wrap with URL prefix middleware  
application = DispatcherMiddleware(simple_app, {'/insights': app})

if __name__ == '__main__':
    from werkzeug.serving import run_simple
    print("🚀 Starting Superset server at http://localhost:8088/insights/")
    print("Press Ctrl+C to stop")
    run_simple('0.0.0.0', 8088, application, use_reloader=False, use_debugger=False)
