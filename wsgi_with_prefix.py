# Licensed to the Apache Software Foundation (ASF) under one
# or more contributor license agreements.  See the NOTICE file
# distributed with this work for additional information
# regarding copyright ownership.  The ASF licenses this file
# to you under the Apache License, Version 2.0 (the
# "License"); you may not use this file except in compliance
# with the License.  You may obtain a copy of the License at
#
#   http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing,
# software distributed under the License is distributed on an
# "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
# KIND, either express or implied.  See the License for the
# specific language governing permissions and limitations
# under the License.

"""
WSGI application with URL prefix support for Superset
This handles both the application routes and static assets under /insights prefix
"""

import os
# Set custom config module BEFORE importing superset
# Force use of custom_superset_config (override any existing)
os.environ['SUPERSET_CONFIG'] = 'custom_superset_config'

from superset.app import create_app
from werkzeug.middleware.dispatcher import DispatcherMiddleware
from werkzeug.wrappers import Response
from werkzeug.middleware.proxy_fix import ProxyFix
try:
    from werkzeug.wsgi import SharedDataMiddleware
except ImportError:
    from werkzeug.middleware.shared_data import SharedDataMiddleware

def simple_app(environ, start_response):
    """Simple app for root path - returns 404 for non-insights paths"""
    path = environ.get('PATH_INFO', '')
    if path.startswith('/api/') or path.startswith('/static/'):
        # These should go to insights, return 404 to indicate wrong routing
        response = Response('Not Found - try /insights' + path, status=404)
        return response(environ, start_response)
    
    response = Response(
        'Superset is running at <a href="/insights/">/insights/</a>', 
        status=200, 
        content_type='text/html'
    )
    return response(environ, start_response)

# Create Superset application with proper static URL path
app = create_app()
# Ensure static files are served with the /insights prefix
app.static_url_path = '/insights/static'

# Configure Flask to generate URLs with the /insights prefix
# This ensures all internal redirects include the prefix
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)

# APPLICATION_ROOT is already set in custom_superset_config.py
# No need to override here as it would conflict

# Configure static assets to be served under the prefix
# This ensures CSS, JS, images are available at /insights/static/*
static_files = {}
if hasattr(app, 'static_folder') and app.static_folder:
    static_files['/static'] = app.static_folder

# Flask-AppBuilder static files are now served via symlink in superset/static/appbuilder
# No need for additional middleware

# Wrap app with static file middleware first
if static_files:
    app = SharedDataMiddleware(app, static_files)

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
                    # If the location header is a relative URL without /insights, add it
                    if header_value.startswith('/') and not header_value.startswith('/insights'):
                        header_value = '/insights' + header_value
                new_headers.append((header_name, header_value))
            return start_response(status, new_headers, exc_info)
        
        # Critical: Set both SCRIPT_NAME and PATH_INFO correctly for Flask URL generation
        # Since this middleware is only applied inside the DispatcherMiddleware for /insights,
        # PATH_INFO already has /insights stripped, so just set SCRIPT_NAME
        environ['SCRIPT_NAME'] = '/insights'
        
        # Ensure HTTP_HOST is set for proper URL generation
        if not environ.get('HTTP_HOST'):
            environ['HTTP_HOST'] = 'localhost:8088'
        
        return self.app(environ, custom_start_response)

# Apply the custom middleware to fix redirects
app = InsightsRedirectMiddleware(app)

# Create a middleware that redirects API calls to the correct prefix
class APIRedirectMiddleware:
    def __init__(self, app):
        self.app = app
        
    def __call__(self, environ, start_response):
        path = environ.get('PATH_INFO', '')
        method = environ.get('REQUEST_METHOD', 'GET')
        
        # If API call or static asset is made without /insights prefix, redirect it
        if path.startswith('/api/') or path.startswith('/superset/') or path.startswith('/static/'):
            # Return redirect to correct path
            new_location = '/insights' + path
            query_string = environ.get('QUERY_STRING', '')
            if query_string:
                new_location += '?' + query_string
            
            # Use 307 Temporary Redirect for POST/PUT/PATCH to preserve HTTP method
            # Use 302 Found for GET requests (traditional redirect)
            if method in ['POST', 'PUT', 'PATCH', 'DELETE']:
                status = '307 Temporary Redirect'
            else:
                status = '302 Found'
            
            response_headers = [('Location', new_location), ('Content-Type', 'text/html')]
            start_response(status, response_headers, None)
            
            body = f'<html><body><p>Redirecting to <a href="{new_location}">{new_location}</a></p></body></html>'
            return [body.encode('utf-8')]
            
        return self.app(environ, start_response)

# Apply API redirect middleware to simple app
redirected_simple_app = APIRedirectMiddleware(simple_app)

# Wrap with URL prefix middleware  
application = DispatcherMiddleware(redirected_simple_app, {'/insights': app})

if __name__ == '__main__':
    from werkzeug.serving import run_simple
    print("🚀 Starting Superset server at http://localhost:8088/insights/")
    print("Press Ctrl+C to stop")
    run_simple('0.0.0.0', 8088, application, use_reloader=False, use_debugger=False)