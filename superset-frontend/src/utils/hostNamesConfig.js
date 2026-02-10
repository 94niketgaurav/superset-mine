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
import { initFeatureFlags } from '@superset-ui/core';
import getBootstrapData from './getBootstrapData';

function getDomainsConfig() {
  const appContainer = document.getElementById('app');
  if (!appContainer) {
    return [];
  }

  // CRITICAL: Always start with current hostname to preserve subdomain
  const availableDomains = new Set([window.location.hostname]);

  // don't do domain sharding if a certain query param is set
  const disableDomainSharding =
    new URLSearchParams(window.location.search).get('disableDomainSharding') ===
    '1';
  if (disableDomainSharding) {
    return Array.from(availableDomains);
  }

  const bootstrapData = getBootstrapData();
  // this module is a little special, it may be loaded before index.jsx,
  // where window.featureFlags get initialized
  // eslint-disable-next-line camelcase
  initFeatureFlags(bootstrapData.common.feature_flags);

  // CRITICAL: Only add SUPERSET_WEBSERVER_DOMAINS if they're different from current hostname
  // This prevents overriding the current subdomain with a different domain
  if (bootstrapData?.common?.conf?.SUPERSET_WEBSERVER_DOMAINS) {
    bootstrapData.common.conf.SUPERSET_WEBSERVER_DOMAINS.forEach(hostName => {
      // Only add if it's different from current hostname (for domain sharding)
      // But ensure current hostname is always first in the array
      if (hostName !== window.location.hostname) {
        availableDomains.add(hostName);
      }
    });
  }
  
  // CRITICAL: Ensure current hostname is always first in the array
  // This ensures getHostName() returns current hostname when currentIndex=0
  const domainsArray = Array.from(availableDomains);
  const currentIndex = domainsArray.indexOf(window.location.hostname);
  if (currentIndex > 0) {
    // Move current hostname to front
    domainsArray.splice(currentIndex, 1);
    domainsArray.unshift(window.location.hostname);
  }
  return domainsArray;
}

export const availableDomains = getDomainsConfig();

export const allowCrossDomain = availableDomains.length > 1;
