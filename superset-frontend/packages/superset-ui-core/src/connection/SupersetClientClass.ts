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
      const currentUrl = new URL(window.location.href);
      const url = new URL(extractedBasePath, currentUrl.origin);
      this.baseUrl = url.href.replace(/\/+$/, ''); // always strip trailing slash
      this.host = url.host;
      this.protocol = url.protocol as Protocol;
      this.basePath = extractedBasePath; // Use the extracted path directly
    } else {
      // baseUrl is a full URL or host/protocol are provided
      const url = new URL(
        host || protocol
          ? `${protocol || 'https:'}//${host || 'localhost'}`
          : baseUrl,
        // baseUrl for API could also be relative, so we provide current location.href
        // as the base of baseUrl
        window.location.href,
      );
      this.baseUrl = url.href.replace(/\/+$/, ''); // always strip trailing slash
      this.host = url.host;
      this.protocol = url.protocol as Protocol;

      // Use the extracted basePath, or try to get it from the parsed URL
      this.basePath = extractedBasePath || (url.pathname !== '/' ? url.pathname : '');
    }

    // DEBUG: Log what basePath we extracted
    console.log('🔧 SupersetClientClass constructor:', {
      inputBaseUrl: baseUrl,
      inputHost: host,
      inputProtocol: protocol,
      extractedBasePathDirect: extractedBasePath,
      finalBaseUrl: this.baseUrl,
      finalBasePath: this.basePath,
      finalHost: this.host,
      finalProtocol: this.protocol,
    });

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
    
    const finalUrl = this.getUrl({ endpoint, host, url });
    
    // Log API call and check for missing /insights prefix
    const urlObj = new URL(finalUrl, window.location.href);
    const hasInsightsPrefix = urlObj.pathname.includes('/insights');
    const isApiCall = urlObj.pathname.includes('/api/');
    
    if (isApiCall && !hasInsightsPrefix && urlObj.origin === window.location.origin) {
      console.error('❌ API CALL MISSING /insights PREFIX:', {
        method: rest.method || 'GET',
        endpoint,
        originalUrl: url,
        finalUrl,
        pathname: urlObj.pathname,
        basePath: this.basePath,
      });
    }
    // else if (isApiCall) {
    //   console.log('✅ API Call:', {
    //     method: rest.method || 'GET',
    //     endpoint: endpoint || url,
    //     url: finalUrl,
    //     hasInsightsPrefix,
    //   });
    // }
    
    return callApiAndParseWithTimeout({
      ...rest,
      credentials: credentials ?? this.credentials,
      mode: mode ?? this.mode,
      url: finalUrl,
      headers: { ...this.headers, ...headers },
      timeout: timeout ?? this.timeout,
      fetchRetryOptions: fetchRetryOptions ?? this.fetchRetryOptions,
    }).catch(res => {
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
    // If a full URL is provided, check if it's to the same origin
    // If so, prepend basePath to the path portion
    if (typeof url === 'string') {
      try {
        const urlObj = new URL(url, window.location.href);
        const currentOrigin = `${this.protocol}//${this.host}`;
        
        // If URL is to the same origin, prepend basePath
        if (urlObj.origin === currentOrigin && this.basePath) {
          // Remove leading slash from pathname if present, then prepend basePath
          const pathWithoutLeadingSlash = urlObj.pathname.startsWith('/')
            ? urlObj.pathname.slice(1)
            : urlObj.pathname;
          const pathWithPrefix = `${this.basePath}/${pathWithoutLeadingSlash}`.replace(/\/+/g, '/');
          urlObj.pathname = pathWithPrefix;
          const finalUrl = urlObj.toString();
          // console.log('🌐 getUrl (full URL with basePath):', { originalUrl: url, basePath: this.basePath, finalUrl });
          return finalUrl;
        }
        // If different origin or no basePath, return as-is
        return url;
      } catch (e) {
        // If URL parsing fails, treat as relative path
        // Fall through to endpoint handling below
      }
    }

    const host = inputHost ?? this.host;
    const cleanHost = host.slice(-1) === '/' ? host.slice(0, -1) : host; // no backslash

    // Prepend basePath (e.g., /insights) to the endpoint
    const cleanEndpoint = endpoint[0] === '/' ? endpoint.slice(1) : endpoint;
    const pathWithPrefix = this.basePath
      ? `${this.basePath}/${cleanEndpoint}`
      : `/${cleanEndpoint}`;

    // Remove any double slashes from the path, but ensure it starts with /
    const cleanPath = pathWithPrefix.replace(/\/+/g, '/');

    // Construct final URL - cleanPath already starts with /, so don't add another /
    const finalUrl = `${this.protocol}//${cleanHost}${cleanPath}`;
    
    // Enhanced logging with /insights check
    const isApiCall = cleanPath.includes('/api/');
    const hasInsightsPrefix = cleanPath.startsWith('/insights');
    
    if (isApiCall && !hasInsightsPrefix && this.basePath) {
      console.warn('⚠️  WARNING: API endpoint missing /insights prefix in getUrl():', {
        endpoint,
        basePath: this.basePath,
        cleanPath,
        finalUrl,
      });
    }
    
    // console.log('🌐 getUrl:', { 
    //   endpoint, 
    //   basePath: this.basePath, 
    //   cleanPath, 
    //   finalUrl,
    //   hasInsightsPrefix: hasInsightsPrefix || cleanPath.startsWith('/insights'),
    // });
    return finalUrl;
  }
}
