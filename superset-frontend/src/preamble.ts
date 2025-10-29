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
import { setConfig as setHotLoaderConfig } from 'react-hot-loader';
import 'abortcontroller-polyfill/dist/abortcontroller-polyfill-only';
import dayjs from 'dayjs';
// eslint-disable-next-line no-restricted-imports
import {
  configure,
  makeApi,
  supersetTheme,
  initFeatureFlags,
} from '@superset-ui/core';
import { merge } from 'lodash';
import setupClient from './setup/setupClient';
import setupColors from './setup/setupColors';
import setupFormatters from './setup/setupFormatters';
import setupDashboardComponents from './setup/setupDashboardComponents';
import { User } from './types/bootstrapTypes';
import getBootstrapData from './utils/getBootstrapData';

if (process.env.WEBPACK_MODE === 'development') {
  setHotLoaderConfig({ logLevel: 'debug', trackTailUpdates: false });
}

// eslint-disable-next-line import/no-mutable-exports
const bootstrapData = getBootstrapData();

// Configure translation
if (typeof window !== 'undefined') {
  configure({ languagePack: bootstrapData.common.language_pack });
  dayjs.locale(bootstrapData.common.locale);
} else {
  configure();
}

// Configure feature flags
initFeatureFlags(bootstrapData.common.feature_flags);

// Setup SupersetClient
setupClient();

// Global HTTP interceptors for URL prefix support
// This handles any API calls that bypass SupersetClient
if (typeof window !== 'undefined' && bootstrapData.common.conf.APPLICATION_ROOT) {
  const applicationRoot = bootstrapData.common.conf.APPLICATION_ROOT;
  
  // 1. Patch window.fetch
  const originalFetch = window.fetch;
  window.fetch = function(input: RequestInfo | URL, init?: RequestInit) {
    let url: string;
    
    if (typeof input === 'string') {
      url = input;
    } else if (input instanceof URL) {
      url = input.toString();
    } else if ('url' in input) {
      url = input.url;
    } else {
      // Fallback for Request object
      url = (input as any).toString();
    }
    
    // If it's a relative API call and doesn't already have the prefix, add it
    if (url.startsWith('/api/') || url.startsWith('/superset/') || url.startsWith('/static/')) {
      if (!url.startsWith(applicationRoot)) {
        if (typeof input === 'string') {
          input = applicationRoot + input;
        } else if (input instanceof URL) {
          input = new URL(applicationRoot + url, input.origin);
        } else if ('url' in input) {
          // Create new Request with modified URL
          input = new Request(applicationRoot + url, input);
        }
      }
    }
    
    return originalFetch.call(window, input, init);
  };

  // 2. Patch XMLHttpRequest for legacy requests
  const originalXHROpen = XMLHttpRequest.prototype.open;
  XMLHttpRequest.prototype.open = function(method: string, url: string | URL, async?: boolean, user?: string | null, password?: string | null) {
    let urlString = url.toString();
    
    // Add prefix to relative API calls
    if (urlString.startsWith('/api/') || urlString.startsWith('/superset/') || urlString.startsWith('/static/')) {
      if (!urlString.startsWith(applicationRoot)) {
        urlString = applicationRoot + urlString;
      }
    }
    
    return originalXHROpen.call(this, method, urlString, async, user, password);
  };

  // 3. Also patch jQuery AJAX if it exists (some legacy parts might use it)
  if (typeof window.jQuery !== 'undefined' && window.jQuery.ajaxPrefilter) {
    window.jQuery.ajaxPrefilter(function(options: any) {
      if (options.url && typeof options.url === 'string') {
        if (options.url.startsWith('/api/') || options.url.startsWith('/superset/') || options.url.startsWith('/static/')) {
          if (!options.url.startsWith(applicationRoot)) {
            options.url = applicationRoot + options.url;
          }
        }
      }
    });
  }
}

setupColors(
  bootstrapData.common.extra_categorical_color_schemes,
  bootstrapData.common.extra_sequential_color_schemes,
);

// Setup number formatters
setupFormatters(
  bootstrapData.common.d3_format,
  bootstrapData.common.d3_time_format,
);

setupDashboardComponents();

export const theme = merge(
  supersetTheme,
  bootstrapData.common.theme_overrides ?? {},
);

const getMe = makeApi<void, User>({
  method: 'GET',
  endpoint: '/api/v1/me/',
});

/**
 * When you re-open the window, we check if you are still logged in.
 * If your session expired or you signed out, we'll redirect to login.
 * If you aren't logged in in the first place (!isActive), then we shouldn't do this.
 */
if (bootstrapData.user?.isActive) {
  document.addEventListener('visibilitychange', () => {
    // we only care about the tab becoming visible, not vice versa
    if (document.visibilityState !== 'visible') return;

    getMe().catch(() => {
      // ignore error, SupersetClient will redirect to login on a 401
    });
  });
}
