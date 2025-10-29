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
import { SupersetClient, logging, ClientConfig } from '@superset-ui/core';
import parseCookie from 'src/utils/parseCookie';
import getBootstrapData from 'src/utils/getBootstrapData';

const bootstrapData = getBootstrapData();

function getDefaultConfiguration(): ClientConfig {
  const csrfNode = document.querySelector<HTMLInputElement>('#csrf_token');
  const csrfToken = csrfNode?.value;

  // when using flask-jwt-extended csrf is set in cookies
  const jwtAccessCsrfCookieName =
    bootstrapData.common.conf.JWT_ACCESS_CSRF_COOKIE_NAME;
  const cookieCSRFToken = parseCookie()[jwtAccessCsrfCookieName] || '';

  return {
    protocol: ['http:', 'https:'].includes(window?.location?.protocol)
      ? (window?.location?.protocol as 'http:' | 'https:')
      : undefined,
    host: window.location?.host || '',
    csrfToken: csrfToken || cookieCSRFToken,
  };
}

export default function setupClient(customConfig: Partial<ClientConfig> = {}) {
  const defaultConfig = getDefaultConfiguration();

  // Get URL prefix configuration from bootstrap data
  const applicationRoot = bootstrapData.common.conf.APPLICATION_ROOT;
  const serverRoot = bootstrapData.common.conf.SERVER_ROOT;

  // Use configuration with URL prefix support
  const config = {
    ...defaultConfig,
    ...customConfig,
  };

  // Set baseUrl based on APPLICATION_ROOT (URL prefix for the app)
  // APPLICATION_ROOT is the path prefix where the entire app is mounted
  if (applicationRoot && applicationRoot !== '/') {
    config.baseUrl = applicationRoot;
  }

  // SERVER_ROOT is typically used for different purposes (e.g., external API base)
  // Only override if explicitly different from APPLICATION_ROOT and no APPLICATION_ROOT is set
  if (!config.baseUrl && serverRoot && serverRoot !== '/') {
    config.baseUrl = serverRoot;
  }

  // Configure SupersetClient synchronously first
  SupersetClient.configure(config);

  // Initialize synchronously to ensure it's ready before other code runs
  try {
    SupersetClient.init();
    
    // Log successful configuration for debugging
    logging.debug('SupersetClient initialized with baseUrl:', config.baseUrl);
  } catch (error) {
    logging.warn('Error initializing SupersetClient', error);
  }
}
