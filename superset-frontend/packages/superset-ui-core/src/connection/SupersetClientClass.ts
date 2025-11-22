/**
 * Licensed to the Apache Software Foundation (ASF) under one
 * or more contributor license agreements.  See the NOTICE file
 * distributed with this work for additional information
 * regarding copyright ownership.  The ASF licenses this file
 * to you under the Apache License, Version 2.0 (the
 * "License"); you may not use this file except in compliance
 * with the License.  You may obtain a copy of the License at
 *
 *   http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing,
 * software distributed under the License is distributed on an
 * "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
 * KIND, either express or implied.  See the License for the
 * specific language governing permissions and limitations
 * under the License.
 */
import callApiAndParseWithTimeout from './callApi/callApiAndParseWithTimeout';
import {
  ClientConfig,
  ClientTimeout,
  Credentials,
  CsrfPromise,
  CsrfToken,
  FetchRetryOptions,
  Headers,
  Host,
  Mode,
  Protocol,
  RequestConfig,
  ParseMethod,
} from './types';
import { DEFAULT_FETCH_RETRY_OPTIONS, DEFAULT_BASE_URL } from './constants';

const defaultUnauthorizedHandler = () => {
  if (!window.location.pathname.startsWith('/login')) {
    window.location.href = `/login?next=${window.location.href}`;
  }
};

export default class SupersetClientClass {
  credentials: Credentials;

  csrfToken?: CsrfToken;

  csrfPromise?: CsrfPromise;

  guestToken?: string;

  guestTokenHeaderName: string;

  fetchRetryOptions?: FetchRetryOptions;

  baseUrl: string;

  protocol: Protocol;

  host: Host;

  headers: Headers;

  mode: Mode;

  timeout: ClientTimeout;

  handleUnauthorized: () => void;

  basePath: string; // Store the path prefix like /insights

  constructor({
    baseUrl = DEFAULT_BASE_URL,
    host,
    protocol,
    headers = {},
    fetchRetryOptions = {},
    mode = 'same-origin',
    timeout,
    credentials = undefined,
    csrfToken = undefined,
    guestToken = undefined,
    guestTokenHeaderName = 'X-GuestToken',
    unauthorizedHandler = defaultUnauthorizedHandler,
  }: ClientConfig = {}) {
    // CRITICAL FIX: Extract basePath BEFORE parsing URL
    // If baseUrl is just a path like '/insights', save it as basePath
    let extractedBasePath = '';
    if (baseUrl && baseUrl.startsWith('/') && !baseUrl.startsWith('//')) {
      // baseUrl is a relative path like '/insights'
      extractedBasePath = baseUrl;
      // For relative paths, we need to construct the URL differently
      // Use current window location as base, but preserve the path
      // CRITICAL: Always use window.location.hostname to preserve current subdomain
      const currentUrl = new URL(window.location.href);
      // Construct URL using current origin to preserve subdomain
      const url = new URL(extractedBasePath, currentUrl.origin);
      this.baseUrl = url.href.replace(/\/+$/, ''); // always strip trailing slash
      // CRITICAL: Use window.location.hostname directly, not url.host
      // This ensures we preserve the current subdomain (e.g., testinsights.okjeeves.tech)
      this.host = window.location.hostname;
      this.protocol = url.protocol as Protocol;
      this.basePath = extractedBasePath; // Use the extracted path directly
    } else {
      // baseUrl is a full URL or host/protocol are provided
      let url: URL;
      if (host || protocol) {
        url = new URL(`${protocol || 'https:'}//${host || 'localhost'}`);
        this.baseUrl = url.href.replace(/\/+$/, ''); // always strip trailing slash
        // When host/protocol are provided, use them directly
        this.host = url.hostname;
        this.protocol = url.protocol as Protocol;
        this.basePath = extractedBasePath || (url.pathname !== '/' ? url.pathname : '');
      } else if (baseUrl && (baseUrl.startsWith('http://') || baseUrl.startsWith('https://'))) {
        // baseUrl is already a full URL - use it directly
        // CRITICAL: Extract pathname for basePath, but use window.location.hostname for host
        // This ensures we preserve the current subdomain (e.g., testinsights.okjeeves.tech)
        // even if baseUrl has a different domain
        url = new URL(baseUrl);
        this.baseUrl = url.href.replace(/\/+$/, ''); // always strip trailing slash
        // CRITICAL: Use window.location.hostname to preserve current subdomain
        // This is intentional - we want API calls to use the current page's domain
        this.host = window.location.hostname;
        this.protocol = url.protocol as Protocol;
        // Extract basePath from the full URL's pathname
        this.basePath = url.pathname !== '/' ? url.pathname : '';
      } else {
        // baseUrl is a relative path - use window.location.href as base
        url = new URL(baseUrl, window.location.href);
        this.baseUrl = url.href.replace(/\/+$/, ''); // always strip trailing slash
        // CRITICAL: Use window.location.hostname to preserve current subdomain
        this.host = window.location.hostname;
        this.protocol = url.protocol as Protocol;
        // Use the extracted basePath, or try to get it from the parsed URL
        this.basePath = extractedBasePath || (url.pathname !== '/' ? url.pathname : '');
      }
    }

    // Removed debug log - only log errors

    this.headers = { Accept: 'application/json', ...headers }; // defaulting accept to json
    this.mode = mode;
    this.timeout = timeout;
    this.credentials = credentials;
    this.csrfToken = csrfToken;
    this.guestToken = guestToken;
    this.guestTokenHeaderName = guestTokenHeaderName;
    this.fetchRetryOptions = {
      ...DEFAULT_FETCH_RETRY_OPTIONS,
      ...fetchRetryOptions,
    };
    if (typeof this.csrfToken === 'string') {
      this.headers = { ...this.headers, 'X-CSRFToken': this.csrfToken };
      this.csrfPromise = Promise.resolve(this.csrfToken);
    }
    if (guestToken) {
      this.headers[guestTokenHeaderName] = guestToken;
    }
    this.handleUnauthorized = unauthorizedHandler;
  }

  async init(force = false): CsrfPromise {
    if (this.isAuthenticated() && !force) {
      return this.csrfPromise as CsrfPromise;
    }
    return this.getCSRFToken();
  }

  async postForm(url: string, payload: Record<string, any>, target = '_blank') {
    if (url) {
      await this.ensureAuth();
      const hiddenForm = document.createElement('form');
      hiddenForm.action = url;
      hiddenForm.method = 'POST';
      hiddenForm.target = target;
      const payloadWithToken: Record<string, any> = {
        ...payload,
        csrf_token: this.csrfToken!,
      };

      if (this.guestToken) {
        payloadWithToken.guest_token = this.guestToken;
      }

      Object.entries(payloadWithToken).forEach(([key, value]) => {
        const data = document.createElement('input');
        data.type = 'hidden';
        data.name = key;
        data.value = value;
        hiddenForm.appendChild(data);
      });

      document.body.appendChild(hiddenForm);
      hiddenForm.submit();
      document.body.removeChild(hiddenForm);
    }
  }

  async reAuthenticate() {
    return this.init(true);
  }

  isAuthenticated(): boolean {
    // if CSRF protection is disabled in the Superset app, the token may be an empty string
    return this.csrfToken !== null && this.csrfToken !== undefined;
  }

  getGuestToken() {
    return this.guestToken;
  }

  async get<T extends ParseMethod = 'json'>(
    requestConfig: RequestConfig & { parseMethod?: T },
  ) {
    return this.request({ ...requestConfig, method: 'GET' });
  }

  async delete<T extends ParseMethod = 'json'>(
    requestConfig: RequestConfig & { parseMethod?: T },
  ) {
    return this.request({ ...requestConfig, method: 'DELETE' });
  }

  async put<T extends ParseMethod = 'json'>(
    requestConfig: RequestConfig & { parseMethod?: T },
  ) {
    return this.request({ ...requestConfig, method: 'PUT' });
  }

  async post<T extends ParseMethod = 'json'>(
    requestConfig: RequestConfig & { parseMethod?: T },
  ) {
    return this.request({ ...requestConfig, method: 'POST' });
  }

  async request<T extends ParseMethod = 'json'>({
    credentials,
    mode,
    endpoint,
    host,
    url,
    headers,
    timeout,
    fetchRetryOptions,
    ignoreUnauthorized = false,
    ...rest
  }: RequestConfig & { parseMethod?: T }) {
    await this.ensureAuth();
    
    // DEBUG: Log inputs to trace where malformed URLs come from
    // Only log if it's malformed (contains /https// or /http//), NOT normal full URLs
    if (typeof endpoint === 'string' && (endpoint.includes('/https//') || endpoint.includes('/http//'))) {
      console.error('🔍 [SupersetClient.request] INPUT endpoint is malformed:', {
        endpoint,
        method: rest.method || 'GET',
        urlParam: url,
        windowLocation: window.location.href,
        windowPathname: window.location.pathname,
        stackTrace: new Error().stack,
      });
    }
    if (typeof url === 'string' && (url.includes('/https//') || url.includes('/http//'))) {
      console.error('🔍 [SupersetClient.request] INPUT url parameter is malformed:', {
        url,
        endpoint,
        method: rest.method || 'GET',
        windowLocation: window.location.href,
        windowPathname: window.location.pathname,
        stackTrace: new Error().stack,
      });
    }
    
    // ROOT CAUSE FIX: If endpoint contains a full URL (malformed), extract the path portion
    // This happens when a full URL is incorrectly passed as endpoint instead of url parameter
    if (typeof endpoint === 'string' && endpoint.trim() !== '') {
      // Check if endpoint looks like a full URL or contains malformed patterns
      if (endpoint.startsWith('http://') || endpoint.startsWith('https://')) {
        // Full URL passed as endpoint - use as url parameter instead
        try {
          new URL(endpoint); // Validate URL format
          url = endpoint; // Use the full URL
          endpoint = ''; // Clear endpoint
        } catch (e) {
          // Invalid URL format, try to extract path
          const pathMatch = endpoint.match(/https?:\/\/[^/]+(\/.*)/);
          if (pathMatch && pathMatch[1]) {
            endpoint = pathMatch[1];
          }
        }
      } else if (endpoint.includes('/https//') || endpoint.includes('/http//') || 
                 endpoint.includes('/https://') || endpoint.includes('/http://')) {
        // Malformed pattern - extract the correct path starting from /insights/api/
        console.warn('⚠️ [SupersetClient.request] Detected malformed endpoint:', endpoint);
        // CRITICAL: Find the LAST occurrence of /insights/api/ (the actual API path)
        const apiPathPattern = '/insights/api/';
        const lastApiIndex = endpoint.lastIndexOf(apiPathPattern);
        if (lastApiIndex >= 0) {
          // Extract everything from /insights/api/ onwards, preserving query string
          const originalEndpoint = endpoint;
          endpoint = endpoint.substring(lastApiIndex);
          console.warn(`    Fixed endpoint: ${originalEndpoint} → ${endpoint}`);
        } else {
          // Fallback: try to find the last /insights/
          const insightsIndices: number[] = [];
          let searchIndex = 0;
          while ((searchIndex = endpoint.indexOf('/insights/', searchIndex)) >= 0) {
            insightsIndices.push(searchIndex);
            searchIndex += 1;
          }
          if (insightsIndices.length > 0) {
            const lastInsightsIndex = insightsIndices[insightsIndices.length - 1];
            const originalEndpoint = endpoint;
            endpoint = endpoint.substring(lastInsightsIndex);
            console.warn(`    Fixed endpoint (fallback /insights/): ${originalEndpoint} → ${endpoint}`);
          } else {
            // Last resort: try /api/
            const fallbackIndex = endpoint.lastIndexOf('/api/');
            if (fallbackIndex >= 0) {
              const originalEndpoint = endpoint;
              endpoint = endpoint.substring(fallbackIndex);
              console.warn(`    Fixed endpoint (last resort /api/): ${originalEndpoint} → ${endpoint}`);
            } else {
              console.error('    Could not fix malformed endpoint:', endpoint);
            }
          }
        }
      }
    }
    
    // If url parameter contains malformed patterns, fix it
    if (typeof url === 'string' && url.trim() !== '') {
      if (!url.startsWith('http://') && !url.startsWith('https://')) {
        // Not a full URL but contains protocol patterns - malformed
        if (url.includes('/https//') || url.includes('/http//') || 
            url.includes('/https://') || url.includes('/http://')) {
          console.warn('⚠️ [SupersetClient.request] Detected malformed url parameter:', url);
          // CRITICAL: Find the LAST occurrence of /insights/api/ (the actual API path)
          const apiPathPattern = '/insights/api/';
          const lastApiIndex = url.lastIndexOf(apiPathPattern);
          if (lastApiIndex >= 0) {
            // Extract everything from /insights/api/ onwards
            const originalUrl = url;
            url = url.substring(lastApiIndex);
            console.warn(`    Fixed url: ${originalUrl} → ${url}`);
          } else {
            // Fallback: try to find the last /insights/
            const insightsIndices: number[] = [];
            let searchIndex = 0;
            while ((searchIndex = url.indexOf('/insights/', searchIndex)) >= 0) {
              insightsIndices.push(searchIndex);
              searchIndex += 1;
            }
            if (insightsIndices.length > 0) {
              const lastInsightsIndex = insightsIndices[insightsIndices.length - 1];
              const originalUrl = url;
              url = url.substring(lastInsightsIndex);
              console.warn(`    Fixed url (fallback /insights/): ${originalUrl} → ${url}`);
            } else {
              // Last resort: try /api/
              const fallbackIndex = url.lastIndexOf('/api/');
              if (fallbackIndex >= 0) {
                const originalUrl = url;
                url = url.substring(fallbackIndex);
                console.warn(`    Fixed url (last resort /api/): ${originalUrl} → ${url}`);
              } else {
                console.error('    Could not fix malformed url:', url);
              }
            }
          }
        }
      }
    }
    
    const finalUrl = this.getUrl({ endpoint, host, url });
    
    return callApiAndParseWithTimeout({
      ...rest,
      credentials: credentials ?? this.credentials,
      mode: mode ?? this.mode,
      url: finalUrl,
      headers: { ...this.headers, ...headers },
      timeout: timeout ?? this.timeout,
      fetchRetryOptions: fetchRetryOptions ?? this.fetchRetryOptions,
    }).catch(async (res) => {
      // Log detailed error information for 400 errors
      if (res?.status === 400) {
        try {
          const errorText = await res.clone().text();
          console.error('❌ [SupersetClient.request] 400 Bad Request:', {
            url: finalUrl,
            method: rest.method || 'GET',
            endpoint: endpoint || url,
            status: res.status,
            statusText: res.statusText,
            errorBody: errorText,
            headers: Object.keys(headers || {}),
            hasBody: !!rest.body,
            bodyPreview: rest.body && typeof rest.body === 'string' ? rest.body.substring(0, 200) : 'N/A',
          });
        } catch (e) {
          console.error('❌ [SupersetClient.request] 400 Bad Request (could not read error body):', {
            url: finalUrl,
            method: rest.method || 'GET',
            endpoint: endpoint || url,
            status: res.status,
            statusText: res.statusText,
            error: e,
          });
        }
      }
      if (res?.status === 401 && !ignoreUnauthorized) {
        this.handleUnauthorized();
      }
      return Promise.reject(res);
    });
  }

  async ensureAuth(): CsrfPromise {
    return (
      this.csrfPromise ??
      // eslint-disable-next-line prefer-promise-reject-errors
      Promise.reject({
        error: `SupersetClient has not been provided a CSRF token, ensure it is
        initialized with \`client.getCSRFToken()\` or try logging in at
        ${this.getUrl({ endpoint: '/login' })}`,
      })
    );
  }

  async getCSRFToken() {
    this.csrfToken = undefined;
    // If we can request this resource successfully, it means that the user has
    // authenticated. If not we throw an error prompting to authenticate.
    this.csrfPromise = callApiAndParseWithTimeout({
      credentials: this.credentials,
      headers: {
        ...this.headers,
      },
      method: 'GET',
      mode: this.mode,
      timeout: this.timeout,
      url: this.getUrl({ endpoint: 'api/v1/security/csrf_token/' }),
      parseMethod: 'json',
    }).then(({ json }) => {
      if (typeof json === 'object') {
        this.csrfToken = json.result as string;
        if (typeof this.csrfToken === 'string') {
          this.headers = { ...this.headers, 'X-CSRFToken': this.csrfToken };
        }
      }
      if (this.isAuthenticated()) {
        return this.csrfToken;
      }
      // eslint-disable-next-line prefer-promise-reject-errors
      return Promise.reject({ error: 'Failed to fetch CSRF token' });
    });
    return this.csrfPromise;
  }

  getUrl({
    host: inputHost,
    endpoint = '',
    url,
  }: {
    endpoint?: string;
    host?: Host;
    url?: string;
  } = {}) {
    // DEBUG: Log inputs to trace where malformed URLs come from
    // Only log if it's malformed (contains /https// or /http//), NOT normal full URLs
    if (typeof url === 'string' && (url.includes('/https//') || url.includes('/http//'))) {
      console.error('🔍 [SupersetClient.getUrl] INPUT url parameter is malformed:', {
        url,
        endpoint,
        inputHost,
        windowLocation: window.location.href,
        windowPathname: window.location.pathname,
        stackTrace: new Error().stack,
      });
    }
    if (typeof endpoint === 'string' && (endpoint.includes('/https//') || endpoint.includes('/http//'))) {
      console.error('🔍 [SupersetClient.getUrl] INPUT endpoint is malformed:', {
        endpoint,
        urlParam: url,
        inputHost,
        windowLocation: window.location.href,
        windowPathname: window.location.pathname,
        stackTrace: new Error().stack,
      });
    }
    
    // CRITICAL: If url parameter is provided, use it (after validation)
    // This takes precedence over endpoint parameter
    if (typeof url === 'string' && url.trim() !== '') {
      // CRITICAL: Check for malformed URLs FIRST, even if it's already a full URL
      // Pattern: https://domain/https//domain/path or /https//domain/path
      if (url.includes('/https//') || url.includes('/http//')) {
        console.error('⚠️ [SupersetClient.getUrl] Detected malformed url parameter:', url);
        // CRITICAL: Find the LAST occurrence of /insights/api/ (the actual API path)
        const apiPathPattern = '/insights/api/';
        const lastApiIndex = url.lastIndexOf(apiPathPattern);
        if (lastApiIndex >= 0) {
          // Extract everything from /insights/api/ onwards
          const originalUrl = url;
          url = url.substring(lastApiIndex);
          console.error(`    ✅ Fixed url: ${originalUrl} → ${url}`);
        } else {
          // Fallback: try to find the last /insights/
          const insightsIndices: number[] = [];
          let searchIndex = 0;
          while ((searchIndex = url.indexOf('/insights/', searchIndex)) >= 0) {
            insightsIndices.push(searchIndex);
            searchIndex += 1;
          }
          if (insightsIndices.length > 0) {
            const lastInsightsIndex = insightsIndices[insightsIndices.length - 1];
            const originalUrl = url;
            url = url.substring(lastInsightsIndex);
            console.error(`    ✅ Fixed url (fallback /insights/): ${originalUrl} → ${url}`);
          } else {
            // Last resort: try to find /api/
            const apiIndex = url.lastIndexOf('/api/');
            if (apiIndex >= 0) {
              const originalUrl = url;
              url = url.substring(apiIndex);
              console.error(`    ✅ Fixed url (last resort /api/): ${originalUrl} → ${url}`);
            } else {
              console.error('    ❌ Could not fix malformed url:', url);
            }
          }
        }
        // Reconstruct as full URL using current origin (not window.location.href which includes path)
        // CRITICAL: window.location.protocol already includes colon (e.g., "https:"), use it directly
        const protocol = window.location.protocol;
        const host = window.location.hostname;
        url = `${protocol}//${host}${url}`;
        console.error(`    ✅ Reconstructed full URL: ${url}`);
        // Return the fixed URL immediately (don't check if it's a full URL again)
        return url;
      }
      
      // If url is already a full URL (and not malformed), return it immediately
      if (url.startsWith('http://') || url.startsWith('https://')) {
        return url;
      }
      
      // If url is a relative path, construct full URL from it
      // Use window.location.hostname to preserve current subdomain
      // CRITICAL: window.location.protocol already includes colon (e.g., "https:"), use it directly
      const protocol = window.location.protocol;
      const host = inputHost ?? window.location.hostname;
      const cleanHost = host.slice(-1) === '/' ? host.slice(0, -1) : host;
      const cleanPath = url.startsWith('/') ? url : `/${url}`;
      return `${protocol}//${cleanHost}${cleanPath}`;
    }

    // ROOT CAUSE FIX: If endpoint is a full URL (shouldn't happen, but handle it)
    // Extract the path portion and treat it as a relative endpoint
    if (typeof endpoint === 'string' && endpoint.trim() !== '') {
      // CRITICAL: Check for malformed endpoints with embedded full URLs FIRST
      // Pattern: /path/to/page/https//domain.com/path or /path/to/page/https://domain.com/path
      if (endpoint.includes('/https//') || endpoint.includes('/http//') || 
          endpoint.includes('/https://') || endpoint.includes('/http://')) {
        // Malformed endpoint detected - extract the correct path starting from /insights/api/
        console.error('⚠️ [SupersetClient.getUrl] Detected malformed endpoint with embedded full URL:', endpoint);
        console.error('    Stack trace:', new Error().stack);
        // CRITICAL: Find the LAST occurrence of /insights/api/ (the actual API path)
        // The malformed URL pattern is: /insights/chart/list/https//domain.com/insights/api/v1/...
        // We need to extract from the LAST /insights/api/ onwards
        const apiPathPattern = '/insights/api/';
        const lastApiIndex = endpoint.lastIndexOf(apiPathPattern);
        if (lastApiIndex >= 0) {
          // Extract everything from /insights/api/ onwards, preserving query string
          const originalEndpoint = endpoint;
          endpoint = endpoint.substring(lastApiIndex);
          console.error(`    ✅ Fixed endpoint: ${originalEndpoint} → ${endpoint}`);
        } else {
          // Fallback: try to find the last /insights/ (but prefer /insights/api/)
          const insightsIndices: number[] = [];
          let searchIndex = 0;
          while ((searchIndex = endpoint.indexOf('/insights/', searchIndex)) >= 0) {
            insightsIndices.push(searchIndex);
            searchIndex += 1;
          }
          if (insightsIndices.length > 0) {
            // Use the LAST occurrence of /insights/ (should be the API path)
            const lastInsightsIndex = insightsIndices[insightsIndices.length - 1];
            const originalEndpoint = endpoint;
            endpoint = endpoint.substring(lastInsightsIndex);
            console.error(`    ✅ Fixed endpoint (fallback /insights/): ${originalEndpoint} → ${endpoint}`);
          } else {
            // Last resort: try /api/
            const fallbackIndex = endpoint.lastIndexOf('/api/');
            if (fallbackIndex >= 0) {
              const originalEndpoint = endpoint;
              endpoint = endpoint.substring(fallbackIndex);
              console.error(`    ✅ Fixed endpoint (last resort /api/): ${originalEndpoint} → ${endpoint}`);
            } else {
              console.error('    ❌ Could not fix malformed endpoint, will attempt to process');
            }
          }
        }
      }
      
      if (endpoint.startsWith('http://') || endpoint.startsWith('https://')) {
        // Full URL passed as endpoint - extract path portion
        try {
          const urlObj = new URL(endpoint);
          endpoint = urlObj.pathname + urlObj.search; // Use path + query string
          console.warn('⚠️ [SupersetClient.getUrl] Full URL passed as endpoint, extracted path:', endpoint);
        } catch (e) {
          // Invalid URL format - try to extract path manually
          const pathMatch = endpoint.match(/https?:\/\/[^/]+(\/.*)/);
          if (pathMatch && pathMatch[1]) {
            endpoint = pathMatch[1];
            console.warn('    Extracted path manually:', endpoint);
          } else {
            // Can't parse - return as-is (will likely fail, but better than malformed URL)
            console.error('    Could not parse full URL, returning as-is');
            return endpoint;
          }
        }
      }
    }

    // CRITICAL: Use window.location.hostname to preserve current subdomain
    // Don't use this.host which might be from initialization with a different subdomain
    // This ensures API calls use the same subdomain as the current page
    const host = inputHost ?? window.location.hostname;
    const cleanHost = host.slice(-1) === '/' ? host.slice(0, -1) : host; // no backslash

    // Removed debug log - only log errors

    // Prepend basePath (e.g., /insights) to the endpoint
    // CRITICAL: Check if endpoint already starts with basePath to avoid double prefix
    const cleanEndpoint = endpoint[0] === '/' ? endpoint.slice(1) : endpoint;
    let pathWithPrefix: string;
    if (this.basePath) {
      // Check if endpoint already starts with basePath (e.g., '/insights/api/v1/...')
      if (endpoint.startsWith(this.basePath)) {
        // Endpoint already has basePath, use as-is (but ensure it starts with /)
        pathWithPrefix = endpoint.startsWith('/') ? endpoint : `/${endpoint}`;
      } else {
        // Endpoint doesn't have basePath, prepend it
        pathWithPrefix = `${this.basePath}/${cleanEndpoint}`;
      }
    } else {
      pathWithPrefix = `/${cleanEndpoint}`;
    }

    // Remove any double slashes from the path, but ensure it starts with /
    let cleanPath = pathWithPrefix.replace(/\/+/g, '/');
    
    // CRITICAL: Final check - if cleanPath still contains malformed patterns, fix it
    // This can happen if the endpoint was fixed but pathWithPrefix construction reintroduced the issue
    if (cleanPath.includes('/https//') || cleanPath.includes('/http//') || 
        cleanPath.includes('/https://') || cleanPath.includes('/http://')) {
      console.error('⚠️ [SupersetClient.getUrl] Detected malformed cleanPath after construction:', cleanPath);
      console.error('    Original endpoint:', endpoint);
      console.error('    pathWithPrefix:', pathWithPrefix);
      // Find the LAST occurrence of /insights/api/ (the actual API path)
      const apiPathPattern = '/insights/api/';
      const lastApiIndex = cleanPath.lastIndexOf(apiPathPattern);
      if (lastApiIndex >= 0) {
        const originalCleanPath = cleanPath;
        cleanPath = cleanPath.substring(lastApiIndex);
        console.error(`    ✅ Fixed cleanPath: ${originalCleanPath} → ${cleanPath}`);
      } else {
        // Fallback: try to find the last /insights/
        const insightsIndices: number[] = [];
        let searchIndex = 0;
        while ((searchIndex = cleanPath.indexOf('/insights/', searchIndex)) >= 0) {
          insightsIndices.push(searchIndex);
          searchIndex += 1;
        }
        if (insightsIndices.length > 0) {
          const lastInsightsIndex = insightsIndices[insightsIndices.length - 1];
          const originalCleanPath = cleanPath;
          cleanPath = cleanPath.substring(lastInsightsIndex);
          console.error(`    ✅ Fixed cleanPath (fallback /insights/): ${originalCleanPath} → ${cleanPath}`);
        } else {
          // Last resort: try /api/
          const fallbackIndex = cleanPath.lastIndexOf('/api/');
          if (fallbackIndex >= 0) {
            const originalCleanPath = cleanPath;
            cleanPath = cleanPath.substring(fallbackIndex);
            console.error(`    ✅ Fixed cleanPath (last resort /api/): ${originalCleanPath} → ${cleanPath}`);
          } else {
            console.error('    ❌ Could not fix malformed cleanPath');
          }
        }
      }
    }

    // Construct final URL - cleanPath already starts with /, so don't add another /
    // CRITICAL: window.location.protocol already includes colon (e.g., "https:"), use it directly
    const protocol = window.location.protocol;
    const finalUrl = `${protocol}//${cleanHost}${cleanPath}`;
    
    // Final validation: if finalUrl still contains malformed patterns, log error
    if (finalUrl.includes('/https//') || finalUrl.includes('/http//')) {
      console.error('❌ [SupersetClient.getUrl] CRITICAL: finalUrl still contains malformed pattern:', finalUrl);
      console.error('    This should not happen - URL construction failed');
    }
    
    return finalUrl;
  }
}
