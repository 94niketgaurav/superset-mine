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

import { useCallback, useEffect } from 'react';
/* eslint camelcase: 0 */
import URI from 'urijs';
import {
  buildQueryContext,
  ensureIsArray,
  getChartBuildQueryRegistry,
  getChartMetadataRegistry,
  SupersetClient,
} from '@superset-ui/core';
import { availableDomains } from 'src/utils/hostNamesConfig';
import { safeStringify } from 'src/utils/safeStringify';
import { optionLabel } from 'src/utils/common';
import { URL_PARAMS } from 'src/constants';
import {
  DISABLE_INPUT_OPERATORS,
  MULTI_OPERATORS,
  OPERATOR_ENUM_TO_OPERATOR_TYPE,
  UNSAVED_CHART_ID,
} from 'src/explore/constants';
import { DashboardStandaloneMode } from 'src/dashboard/util/constants';

export function getChartKey(explore) {
  const { slice, form_data } = explore;
  return slice?.slice_id ?? form_data?.slice_id ?? UNSAVED_CHART_ID;
}

let requestCounter = 0;
export function getHostName(allowDomainSharding = false) {
  // CRITICAL: Always return current hostname unless domain sharding is explicitly enabled
  // This ensures subdomains are preserved (e.g., testinsights.okjeeves.tech)
  if (!allowDomainSharding) {
    return window.location.hostname;
  }
  
  let currentIndex = 0;
  if (allowDomainSharding && availableDomains.length > 1) {
    currentIndex = requestCounter % availableDomains.length;
    requestCounter += 1;

    // if domain sharding is enabled, skip main domain for fetching chart API
    // leave main domain free for other calls like fav star, save change, etc.
    // to make dashboard be responsive when it's loading large number of charts
    if (currentIndex === 0 && availableDomains.length > 1) {
      currentIndex += 1;
      requestCounter += 1;
    }
  }
  // Ensure we don't go out of bounds
  if (currentIndex >= availableDomains.length) {
    currentIndex = 0;
  }
  return availableDomains[currentIndex] || window.location.hostname;
}

export function getAnnotationJsonUrl(slice_id, force) {
  // Temporarily disable annotation URLs to test GET vs POST requests
  return null;
  
  if (slice_id === null || slice_id === undefined) {
    return null;
  }

  const uri = URI(window.location.search);
  return uri
    .pathname('/api/v1/chart/data')
    .search({
      form_data: safeStringify({ slice_id }),
      force,
    })
    .toString();
}

export function getURIDirectory(endpointType = 'base') {
  // Building the directory part of the URI
  if (
    ['full', 'json', 'csv', 'query', 'results', 'samples'].includes(
      endpointType,
    )
  ) {
    return '/superset/explore_json/';
  }
  return '/explore/';
}

export function mountExploreUrl(endpointType, extraSearch = {}, force = false) {
  // CRITICAL: React Router has basename='/insights'
  // Return paths relative to basename for React Router's history.push() compatibility
  // Callers using window.history.pushState() should prepend /insights themselves
  const directory = getURIDirectory(endpointType);
  const search = {};
  Object.keys(extraSearch).forEach(key => {
    search[key] = extraSearch[key];
  });
  if (endpointType === URL_PARAMS.standalone.name) {
    if (force) {
      search.force = '1';
    }
    search.standalone = DashboardStandaloneMode.HideNav;
  }

  // Return path relative to basename (React Router will prepend basename automatically)
  const uri = new URI(directory);
  return uri.search(search).toString();
}

export function getChartDataUri({ path, qs, allowDomainSharding = false }) {
  // CRITICAL: Prepend /insights prefix to all API paths
  // This ensures URLs work correctly when Superset is mounted under /insights
  const applicationRoot = '/insights';
  const prefixedPath = path.startsWith(applicationRoot) ? path : `${applicationRoot}${path}`;
  
  // CRITICAL: Return a relative path URI object, NOT a full URL
  // SupersetClient.getUrl() will construct the full URL using window.location.hostname
  // This prevents malformed URLs where full URLs get appended to page paths
  let uri = new URI({
    path: prefixedPath,
  });
  if (qs) {
    uri = uri.search(qs);
  }
  
  // Return URI object with relative path (no hostname/protocol)
  // SupersetClient will construct the full URL using window.location.hostname
  return uri;
}

/**
 * This gets the minimal url for the given form data.
 * If there are dashboard overrides present in the form data,
 * they will not be included in the url.
 */
export function getExploreUrl({
  formData,
  endpointType = 'base',
  force = false,
  curUrl = null,
  requestParams = {},
  allowDomainSharding = false,
  method = 'POST',
}) {
  if (!formData.datasource) {
    return null;
  }

  // label_colors should not pollute the URL
  // eslint-disable-next-line no-param-reassign
  delete formData.label_colors;

  let uri = getChartDataUri({ path: '/', allowDomainSharding });
  if (curUrl) {
    // CRITICAL: If curUrl is a full URL, extract only the search params
    // Don't use the full URL as it could cause malformed URLs
    if (typeof curUrl === 'string' && (curUrl.startsWith('http://') || curUrl.startsWith('https://'))) {
      // Full URL provided - extract search params only
      try {
        const urlObj = new URL(curUrl);
        // Extract search string (includes the '?' if present, or empty string)
        const searchString = urlObj.search || '';
        uri = URI(searchString || '?'); // URI('') might not work, use '?' as fallback
      } catch (e) {
        // Invalid URL format - try to extract search params manually
        const searchMatch = curUrl.match(/[?#](.*)/);
        if (searchMatch && searchMatch[1]) {
          uri = URI('?' + searchMatch[1]);
        } else {
          // No search params found - keep the original uri from getChartDataUri
          // This maintains backward compatibility
        }
      }
    } else {
      // Relative URL, path, or non-string - use original logic
      // This maintains backward compatibility with existing code
      uri = URI(URI(curUrl).search());
    }
  }

  const directory = getURIDirectory(endpointType);

  // Building the querystring (search) part of the URI
  const search = uri.search(true);
  const { slice_id, extra_filters, adhoc_filters, viz_type } = formData;
  if (slice_id) {
    const form_data = { slice_id };
    if (method === 'GET') {
      form_data.viz_type = viz_type;
      if (extra_filters && extra_filters.length) {
        form_data.extra_filters = extra_filters;
      }
      if (adhoc_filters && adhoc_filters.length) {
        form_data.adhoc_filters = adhoc_filters;
      }
    }
    search.form_data = safeStringify(form_data);
  }
  if (force) {
    search.force = 'true';
  }
  if (endpointType === 'csv') {
    search.csv = 'true';
  }
  if (endpointType === URL_PARAMS.standalone.name) {
    search.standalone = '1';
  }
  if (endpointType === 'query') {
    search.query = 'true';
  }
  if (endpointType === 'results') {
    search.results = 'true';
  }
  if (endpointType === 'samples') {
    search.samples = 'true';
  }
  const paramNames = Object.keys(requestParams);
  if (paramNames.length) {
    paramNames.forEach(name => {
      if (requestParams.hasOwnProperty(name)) {
        search[name] = requestParams[name];
      }
    });
  }
  return uri.search(search).directory(directory).toString();
}

export const getQuerySettings = formData => {
  const vizMetadata = getChartMetadataRegistry().get(formData.viz_type);
  return [
    vizMetadata?.useLegacyApi ?? false,
    vizMetadata?.parseMethod ?? 'json-bigint',
  ];
};

export const buildV1ChartDataPayload = ({
  formData,
  force,
  resultFormat,
  resultType,
  setDataMask,
  ownState,
}) => {
  const buildQuery =
    getChartBuildQueryRegistry().get(formData.viz_type) ??
    (buildQueryformData =>
      buildQueryContext(buildQueryformData, baseQueryObject => [
        {
          ...baseQueryObject,
        },
      ]));
  return buildQuery(
    {
      ...formData,
      force,
      result_format: resultFormat,
      result_type: resultType,
    },
    {
      ownState,
      hooks: {
        setDataMask,
      },
    },
  );
};

export const getLegacyEndpointType = ({ resultType, resultFormat }) =>
  resultFormat === 'csv' ? resultFormat : resultType;

export const exportChart = ({
  formData,
  resultFormat = 'json',
  resultType = 'full',
  force = false,
  ownState = {},
}) => {
  let url;
  let payload;
  const [useLegacyApi, parseMethod] = getQuerySettings(formData);
  if (useLegacyApi) {
    const endpointType = getLegacyEndpointType({ resultFormat, resultType });
    url = getExploreUrl({
      formData,
      endpointType,
      allowDomainSharding: false,
    });
    payload = formData;
  } else {
    // CRITICAL: Use getChartDataUri() to ensure /insights prefix is included
    // This fixes exports from embedded dashboards that were missing the prefix
    // Ensure the path starts with / to make it an absolute path from domain root
    const chartDataUri = getChartDataUri({ path: '/api/v1/chart/data' });
    url = chartDataUri.toString();
    // Ensure URL starts with / to make it absolute from domain root (not relative to current path)
    if (!url.startsWith('/')) {
      url = '/' + url;
    }
    payload = buildV1ChartDataPayload({
      formData,
      force,
      resultFormat,
      resultType,
      ownState,
      parseMethod,
    });
  }

  SupersetClient.postForm(url, { form_data: safeStringify(payload) });
};

export const exploreChart = (formData, requestParams) => {
  const url = getExploreUrl({
    formData,
    endpointType: 'base',
    allowDomainSharding: false,
    requestParams,
  });
  SupersetClient.postForm(url, { form_data: safeStringify(formData) });
};

export const useDebouncedEffect = (effect, delay, deps) => {
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const callback = useCallback(effect, deps);

  useEffect(() => {
    const handler = setTimeout(() => {
      callback();
    }, delay);

    return () => {
      clearTimeout(handler);
    };
  }, [callback, delay]);
};

export const getSimpleSQLExpression = (subject, operator, comparator) => {
  const isMulti =
    [...MULTI_OPERATORS]
      .map(op => OPERATOR_ENUM_TO_OPERATOR_TYPE[op].operation)
      .indexOf(operator) >= 0;
  const showComparator =
    DISABLE_INPUT_OPERATORS.map(
      op => OPERATOR_ENUM_TO_OPERATOR_TYPE[op].operation,
    ).indexOf(operator) === -1;
  // If returned value is an object after changing dataset
  let expression =
    typeof subject === 'object'
      ? (subject?.column_name ?? '')
      : (subject ?? '');
  if (subject && operator) {
    expression += ` ${operator}`;
    const firstValue =
      isMulti && Array.isArray(comparator) ? comparator[0] : comparator;
    const comparatorArray = ensureIsArray(comparator);
    const isString =
      firstValue !== undefined && Number.isNaN(Number(firstValue));
    const quote = isString ? "'" : '';
    const [prefix, suffix] = isMulti ? ['(', ')'] : ['', ''];
    if (comparatorArray.length > 0 && showComparator) {
      const formattedComparators = comparatorArray
        .map(val => optionLabel(val))
        .map(
          val =>
            `${quote}${isString ? String(val).replace(/'/g, "''") : val}${quote}`,
        );
      expression += ` ${prefix}${formattedComparators.join(', ')}${suffix}`;
    }
  }
  return expression;
};

export function formatSelectOptions(options) {
  return options.map(opt => [opt, opt.toString()]);
}
