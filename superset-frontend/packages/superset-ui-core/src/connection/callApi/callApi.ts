/*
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

import 'whatwg-fetch';
import fetchRetry from 'fetch-retry';
import { CallApi, Payload, JsonValue, JsonObject } from '../types';
import {
  CACHE_AVAILABLE,
  CACHE_KEY,
  HTTP_STATUS_NOT_MODIFIED,
  HTTP_STATUS_OK,
} from '../constants';

function tryParsePayload(payload: Payload) {
  try {
    return typeof payload === 'string'
      ? (JSON.parse(payload) as JsonValue)
      : payload;
  } catch (error) {
    throw new Error(`Invalid payload:\n\n${payload}`);
  }
}

/**
 * Try appending search params to an URL if needed.
 * CRITICAL: If partialUrl is already a full URL, use it directly.
 * Only use window.location.href as base if partialUrl is a relative path.
 */
function getFullUrl(partialUrl: string, params: CallApi['searchParams']) {
  // DEBUG: Log input to trace where malformed URLs come from
  // Only log if it's malformed (contains /https// or /http//), NOT normal full URLs
  if (typeof partialUrl === 'string' && (partialUrl.includes('/https//') || partialUrl.includes('/http//'))) {
    console.error('🔍 [getFullUrl] INPUT partialUrl is malformed:', {
      partialUrl,
      params,
      windowLocation: window.location.href,
      windowPathname: window.location.pathname,
      stackTrace: new Error().stack,
    });
  }
  
  // CRITICAL: Fix malformed URLs FIRST, even if it's already a full URL
  // Pattern: https://domain/https//domain/path or /path/to/page/https//domain.com/path
  if (typeof partialUrl === 'string' && (partialUrl.includes('/https//') || partialUrl.includes('/http//') || 
      partialUrl.includes('/https://') || partialUrl.includes('/http://'))) {
    console.error('⚠️ [getFullUrl] Detected malformed partialUrl:', partialUrl);
    console.error('    Stack trace:', new Error().stack);
    // Find the LAST occurrence of /insights/api/ (the actual API path)
    // The malformed URL pattern is: /insights/chart/list/https//domain.com/insights/api/v1/...
    // or: https://domain/https//domain/insights/api/v1/...
    // We need to extract from the LAST /insights/api/ onwards
    const apiPathPattern = '/insights/api/';
    const lastApiIndex = partialUrl.lastIndexOf(apiPathPattern);
    if (lastApiIndex >= 0) {
      // Extract everything from /insights/api/ onwards (including query string)
      const originalPartialUrl = partialUrl;
      partialUrl = partialUrl.substring(lastApiIndex);
      console.error(`    ✅ Fixed partialUrl: ${originalPartialUrl} → ${partialUrl}`);
    } else {
      // Fallback: try to find the last /insights/ (but prefer /insights/api/)
      const insightsIndices: number[] = [];
      let searchIndex = 0;
      while ((searchIndex = partialUrl.indexOf('/insights/', searchIndex)) >= 0) {
        insightsIndices.push(searchIndex);
        searchIndex += 1;
      }
      if (insightsIndices.length > 0) {
        // Use the LAST occurrence of /insights/ (should be the API path)
        const lastInsightsIndex = insightsIndices[insightsIndices.length - 1];
        const originalPartialUrl = partialUrl;
        partialUrl = partialUrl.substring(lastInsightsIndex);
        console.error(`    ✅ Fixed partialUrl (fallback /insights/): ${originalPartialUrl} → ${partialUrl}`);
      } else {
        // Last resort: try to find /api/
        const apiIndex = partialUrl.lastIndexOf('/api/');
        if (apiIndex >= 0) {
          const originalPartialUrl = partialUrl;
          partialUrl = partialUrl.substring(apiIndex);
          console.error(`    ✅ Fixed partialUrl (last resort /api/): ${originalPartialUrl} → ${partialUrl}`);
        } else {
          console.error('    ❌ Could not fix malformed partialUrl');
        }
      }
    }
    // Reconstruct as full URL using current origin (not window.location.href which includes path)
    // CRITICAL: window.location.protocol already includes colon (e.g., "https:"), use it directly
    const protocol = window.location.protocol;
    const host = window.location.hostname;
    partialUrl = `${protocol}//${host}${partialUrl}`;
    console.error(`    ✅ Reconstructed full URL: ${partialUrl}`);
    // Return the fixed URL immediately (don't check if it's a full URL again)
    return partialUrl;
  }
  
  // CRITICAL: If partialUrl is already a full URL (and not malformed), use it directly
  if (partialUrl.startsWith('http://') || partialUrl.startsWith('https://')) {
    if (params) {
      // Full URL with search params - append them
      try {
        const url = new URL(partialUrl);
        const search =
          params instanceof URLSearchParams ? params : new URLSearchParams(params);
        // Append search params (don't override existing ones)
        for (const [key, value] of search.entries()) {
          url.searchParams.append(key, value);
        }
        return url.href;
      } catch (e) {
        // Invalid URL format - return as-is
        console.warn('⚠️ [getFullUrl] Invalid full URL format:', partialUrl, e);
        return partialUrl;
      }
    }
    return partialUrl;
  }
  
  // Relative path - use window.location.href as base
  // CRITICAL: Use window.location.origin instead of window.location.href to avoid including pathname
  // This prevents malformed URLs when partialUrl contains protocol patterns
  const baseUrl = window.location.origin; // e.g., "https://testinsights.314ecorp.tech"
  
  if (params) {
    const url = new URL(partialUrl, baseUrl);
    const search =
      params instanceof URLSearchParams ? params : new URLSearchParams(params);
    // will completely override any existing search params
    url.search = search.toString();
    return url.href;
  }
  // Convert relative path to full URL
  return new URL(partialUrl, baseUrl).href;
}

/**
 * Fetch an API response and returns the corresponding json.
 *
 * @param {Payload} postPayload payload to send as FormData in a post form
 * @param {Payload} jsonPayload json payload to post, will automatically add Content-Type header
 * @param {string} stringify whether to stringify field values when post as formData
 */
export default async function callApi({
  body,
  cache = 'default',
  credentials = 'same-origin',
  fetchRetryOptions,
  headers,
  method = 'GET',
  mode = 'same-origin',
  postPayload,
  jsonPayload,
  redirect = 'follow',
  signal,
  stringify = true,
  url: url_,
  searchParams,
}: CallApi): Promise<Response> {
  const fetchWithRetry = fetchRetry(fetch, fetchRetryOptions);
  const url = getFullUrl(url_, searchParams);

  const request = {
    body,
    cache,
    credentials,
    headers,
    method,
    mode,
    redirect,
    signal,
  };

  if (
    method === 'GET' &&
    cache !== 'no-store' &&
    cache !== 'reload' &&
    CACHE_AVAILABLE &&
    window.location?.protocol === 'https:'
  ) {
    let supersetCache: Cache | null = null;
    try {
      supersetCache = await caches.open(CACHE_KEY);
      const cachedResponse = await supersetCache.match(url);
      if (cachedResponse) {
        // if we have a cached response, send its ETag in the
        // `If-None-Match` header in a conditional request
        const etag = cachedResponse.headers.get('Etag') as string;
        request.headers = { ...request.headers, 'If-None-Match': etag };
      }
    } catch {
      // If superset is in an iframe and third-party cookies are disabled, caches.open throws
    }

    const response = await fetchWithRetry(url, request);

    if (supersetCache && response.status === HTTP_STATUS_NOT_MODIFIED) {
      const cachedFullResponse = await supersetCache.match(url);
      if (cachedFullResponse) {
        return cachedFullResponse.clone();
      }
      throw new Error('Received 304 but no content is cached!');
    }
    if (
      supersetCache &&
      response.status === HTTP_STATUS_OK &&
      response.headers.get('Etag')
    ) {
      supersetCache.delete(url);
      supersetCache.put(url, response.clone());
    }

    return response;
  }

  if (method === 'POST' || method === 'PATCH' || method === 'PUT') {
    if (postPayload && jsonPayload) {
      throw new Error('Please provide only one of jsonPayload or postPayload');
    }
    if (postPayload instanceof FormData) {
      request.body = postPayload;
    } else if (postPayload) {
      const payload = tryParsePayload(postPayload);
      if (payload && typeof payload === 'object') {
        // using FormData has the effect that Content-Type header is set to `multipart/form-data`,
        // not e.g., 'application/x-www-form-urlencoded'
        const formData: FormData = new FormData();
        Object.keys(payload).forEach(key => {
          const value = (payload as JsonObject)[key] as JsonValue;
          if (typeof value !== 'undefined') {
            let valueString;
            try {
              // We have seen instances where casting to String() throws error
              // This check allows all valid attributes to be appended to the formData
              // while logging error to console for any attribute that fails the cast to String
              valueString = stringify ? JSON.stringify(value) : String(value);
            } catch (e) {
              // eslint-disable-next-line no-console
              console.error(
                `Unable to convert attribute '${key}' to a String(). '${key}' was not added to the formData in request.body for call to ${url}`,
                value,
                e,
              );
            }
            if (valueString !== undefined) {
              formData.append(key, valueString);
            }
          }
        });
        request.body = formData;
      }
    }
    if (jsonPayload !== undefined) {
      request.body = JSON.stringify(jsonPayload);
      request.headers = {
        ...request.headers,
        'Content-Type': 'application/json',
      };
    }
  }

  return fetchWithRetry(url, request);
}
