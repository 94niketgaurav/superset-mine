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
import {
  ensureIsArray,
  isFeatureEnabled,
  FeatureFlag,
  makeApi,
  SupersetClient,
  logging,
  getClientErrorObject,
  parseErrorJson,
  SupersetError,
} from '@superset-ui/core';
import getBootstrapData from 'src/utils/getBootstrapData';

type AsyncEvent = {
  id?: string | null;
  channel_id: string;
  job_id: string;
  user_id?: string;
  status: string;
  errors?: SupersetError[];
  result_url: string | null;
};

type CachedDataResponse = {
  status: string;
  data: any;
};
type AppConfig = Record<string, any>;
type ListenerFn = (asyncEvent: AsyncEvent) => Promise<any>;

const TRANSPORT_POLLING = 'polling';
const TRANSPORT_WS = 'ws';

// Event buffer: Store events that arrive before listeners are registered
// Key: job_id, Value: Array of events for that job_id
const eventBuffer: Map<string, AsyncEvent[]> = new Map();
const MAX_BUFFER_SIZE = 10; // Maximum events to buffer per job_id
const JOB_STATUS = {
  PENDING: 'pending',
  RUNNING: 'running',
  ERROR: 'error',
  DONE: 'done',
};
const LOCALSTORAGE_KEY = 'last_async_event_id';
const POLLING_URL = '/api/v1/async_event/';
const RETRY_DELAY = 100;

let config: AppConfig;
let transport: string;
let pollingDelayMs: number;
let pollingTimeoutId: number;
let listenersByJobId: Record<string, ListenerFn>;
let retriesByJobId: Record<string, number>;
let lastReceivedEventId: string | null | undefined;

const addListener = (id: string, fn: any) => {
  listenersByJobId[id] = fn;
};

const removeListener = (id: string) => {
  if (!listenersByJobId[id]) return;
  delete listenersByJobId[id];
};

const fetchCachedData = async (
  asyncEvent: AsyncEvent,
  retryCount = 0,
): Promise<CachedDataResponse> => {
  const MAX_RETRIES = 1; // Only 1 retry for minimal delay
  const RETRY_DELAY = 50; // Very short delay (50ms) for faster response
  
  let status = 'success';
  let data;
  try {
    // Fetch data immediately - backend should have it cached by the time DONE event arrives
    // The backend caches data BEFORE sending the DONE event, so this should succeed immediately
    const { json } = await SupersetClient.get({
      endpoint: String(asyncEvent.result_url),
    });
    data = 'result' in json ? json.result : json;
    
    // Data should be available immediately after DONE event
    // Only retry on actual 404 errors (cache not ready yet, though this is rare)
  } catch (response) {
    // Only retry on 404 (cache might not be ready yet, though this is rare)
    // 202 should not happen here since we only fetch after DONE event
    if (response.status === 404 && retryCount < MAX_RETRIES) {
      logging.debug(
        `Cache not ready for job_id: ${asyncEvent.job_id} (404), ` +
        `retrying once (${retryCount + 1}/${MAX_RETRIES})...`
      );
      // Very short delay before retrying (data might still be finalizing in cache)
      await new Promise(resolve => setTimeout(resolve, RETRY_DELAY));
      return fetchCachedData(asyncEvent, retryCount + 1);
    }
    status = 'error';
    data = await getClientErrorObject(response);
  }

  return { status, data };
};

// Timeout values will be read from config (set via environment variables)
// Defaults are provided as fallback
let ASYNC_QUERY_TIMEOUT_MS = 1 * 60 * 1000; // Default: 1 minute
let NO_ACTIVITY_TIMEOUT_MS = 30 * 1000; // Default: 30 seconds

export const waitForAsyncData = async (asyncResponse: AsyncEvent) =>
  new Promise((resolve, reject) => {
    const jobId = asyncResponse.job_id;
    logging.debug(`Setting up listener for async job_id: ${jobId}`);
    
    // Read timeout values from config (set via environment variables)
    // These are updated in init() function when config is loaded
    const asyncQueryTimeoutMs = config?.GLOBAL_ASYNC_QUERIES_TIMEOUT_MS || ASYNC_QUERY_TIMEOUT_MS;
    const noActivityTimeoutMs = config?.GLOBAL_ASYNC_QUERIES_NO_ACTIVITY_TIMEOUT_MS || NO_ACTIVITY_TIMEOUT_MS;
    
    let hasReceivedAnyEvent = false;
    let timeoutId: number;
    let noActivityTimeoutId: number;
    
    // Helper function to clear all timeouts
    const clearAllTimeouts = () => {
      if (timeoutId) clearTimeout(timeoutId);
      if (noActivityTimeoutId) clearTimeout(noActivityTimeoutId);
    };
    
    // Helper function to set overall timeout
    const setOverallTimeout = () => {
      if (timeoutId) clearTimeout(timeoutId);
      timeoutId = window.setTimeout(() => {
        removeListener(jobId);
        clearAllTimeouts();
        const error = new Error(
          `Async query timeout: Job ${jobId} did not complete within ${asyncQueryTimeoutMs / 1000}s`
        );
        logging.error(`⏱️  ${error.message}`);
        reject(error);
      }, asyncQueryTimeoutMs);
    };
    
    // Set up initial timeout to prevent infinite waiting (overall timeout)
    setOverallTimeout();
    
    // Set up "no activity" timeout to detect stuck queries
    // This fires if we don't receive ANY events (not even PENDING or RUNNING) within configured time
    noActivityTimeoutId = window.setTimeout(() => {
      if (!hasReceivedAnyEvent) {
        removeListener(jobId);
        clearAllTimeouts();
        const error = new Error(
          `Async query appears stuck: Job ${jobId} did not send any events (not even RUNNING status) within ${noActivityTimeoutMs / 1000}s`
        );
        logging.error(`⏱️  ${error.message}`);
        reject(error);
      }
    }, noActivityTimeoutMs);
    
    // Track when job was first seen in PENDING status
    let pendingStartTime: number | null = null;
    const PENDING_TIMEOUT_MS = 60 * 1000; // 60 seconds - if job stays PENDING this long, consider it stuck
    
    const listener = async (asyncEvent: AsyncEvent) => {
      const eventJobId = asyncEvent.job_id;
      const eventStatus = asyncEvent.status;
      const eventChannelId = asyncEvent.channel_id;
      
      // CRITICAL: Verify job_id matches - if not, this event is for a different job
      if (eventJobId !== jobId) {
        logging.warn(
          `⚠️  Job ID mismatch in listener: expected ${jobId}, got ${eventJobId}. ` +
          `This event will be ignored. channel_id: ${eventChannelId}, status: ${eventStatus}`
        );
        return; // Ignore events for different jobs
      }
      
      logging.debug(
        `Listener triggered for job_id: ${jobId}, status: ${eventStatus}, ` +
        `channel_id: ${eventChannelId}, event_id: ${asyncEvent.id || 'none'}`
      );
      
      // Mark that we've received at least one event
      hasReceivedAnyEvent = true;
      
      // Clear "no activity" timeout since we received an event
      if (noActivityTimeoutId) {
        clearTimeout(noActivityTimeoutId);
        noActivityTimeoutId = 0;
      }
      
      // CRITICAL: Track PENDING status duration - if job stays PENDING too long, timeout it
      if (asyncEvent.status === JOB_STATUS.PENDING) {
        if (pendingStartTime === null) {
          // First time seeing PENDING - record the time
          pendingStartTime = Date.now();
          logging.debug(`Job ${jobId} entered PENDING status, tracking duration`);
        } else {
          // Still PENDING - check if it's been too long
          const pendingDuration = Date.now() - pendingStartTime;
          if (pendingDuration > PENDING_TIMEOUT_MS) {
            // Job has been PENDING for too long - consider it stuck and timeout
            logging.error(
              `⏱️  Job ${jobId} has been PENDING for ${pendingDuration / 1000}s, timing out as stuck`
            );
            removeListener(jobId);
            clearAllTimeouts();
            const error = new Error(
              `Async query stuck: Job ${jobId} remained in PENDING status for ${pendingDuration / 1000}s without transitioning to RUNNING. This usually means Celery workers are not processing tasks.`
            );
            // Add error_type to match SupersetApiError format
            (error as any).error_type = 'ASYNC_QUERY_STUCK';
            (error as any).status = 408; // Request Timeout
            reject(error);
            return;
          }
        }
        // Don't reset overall timeout for PENDING events - let it timeout if stuck
        // Only reset timeout when we see RUNNING or DONE (actual progress)
        // But still process PENDING events to track them
        logging.debug(`Job ${jobId} still PENDING (${Math.round((Date.now() - (pendingStartTime || Date.now())) / 1000)}s), waiting for RUNNING...`);
        return; // Don't process PENDING events further - just track them
      } else if (asyncEvent.status === JOB_STATUS.RUNNING) {
        // Job transitioned to RUNNING - clear PENDING tracking and reset timeout
        if (pendingStartTime !== null) {
          const pendingDuration = Date.now() - pendingStartTime;
          logging.debug(`Job ${jobId} transitioned to RUNNING after ${pendingDuration / 1000}s in PENDING`);
        }
        pendingStartTime = null;
        // Re-set overall timeout when we receive RUNNING event (query is actually executing)
        setOverallTimeout();
      } else {
        // DONE or ERROR - clear PENDING tracking
        pendingStartTime = null;
        // Re-set overall timeout for final states (in case of retries)
        setOverallTimeout();
      }
      
      switch (asyncEvent.status) {
        case JOB_STATUS.DONE: {
          // CRITICAL: Verify result_url is present before attempting to fetch
          if (!asyncEvent.result_url || asyncEvent.result_url === 'null' || asyncEvent.result_url === '') {
            logging.error(
              `❌ DONE event received for job_id: ${jobId} but result_url is missing or empty! ` +
              `Event data: ${JSON.stringify(asyncEvent).substring(0, 200)}`
            );
            clearAllTimeouts();
            removeListener(jobId);
            reject(new Error(
              `Async query completed but result_url is missing. ` +
              `This indicates the backend did not properly cache the result. ` +
              `Job ID: ${jobId}`
            ));
            return;
          }
          
          logging.debug(`Job ${jobId} completed, fetching cached data immediately from: ${asyncEvent.result_url}`);
          try {
            // Fetch data immediately - no delays
            // The backend has already cached the data, so this should be fast
            let { data, status } = await fetchCachedData(asyncEvent); // eslint-disable-line prefer-const
            
            // Defensive handling: Ensure data is properly structured
            // Chart data can be in different formats:
            // 1. Array directly: [{ data: [...], colnames: [...], ... }]
            // 2. Object with result: { result: [{ data: [...], ... }] }
            // 3. Object with data property: { data: [...], colnames: [...], ... }
            if (status === 'success') {
              try {
                // If data is undefined or null, return empty array
                if (data === undefined || data === null) {
                  logging.warn(`Received undefined/null data for job_id: ${jobId}, returning empty array`);
                  data = [];
                } else if (typeof data === 'object' && !Array.isArray(data)) {
                  // If data is an object, check if it has a 'result' property (nested structure)
                  if ('result' in data && data.result !== undefined) {
                    data = ensureIsArray(data.result);
                  } else if ('data' in data && Array.isArray(data.data)) {
                    // If data has a 'data' property that's an array, wrap the whole object in an array
                    // This handles cases where the API returns { data: [...], colnames: [...], ... }
                    data = [data];
                  } else {
                    // Otherwise, ensure it's an array
                    data = ensureIsArray(data);
                  }
                } else {
                  // If it's already an array or primitive, ensure it's an array
                  data = ensureIsArray(data);
                }
                
                // Final validation: Ensure data is an array and each element has the expected structure
                if (!Array.isArray(data)) {
                  logging.warn(`Data is not an array after processing for job_id: ${jobId}, type: ${typeof data}, wrapping in array`);
                  data = [data];
                }
                
                // Validate array elements have expected structure (defensive check)
                if (Array.isArray(data) && data.length > 0) {
                  // Check if first element has expected chart data structure
                  const firstElement = data[0];
                  if (firstElement && typeof firstElement === 'object') {
                    // If it has 'data' property, ensure it's an array
                    if ('data' in firstElement && !Array.isArray(firstElement.data)) {
                      logging.warn(`First element has non-array 'data' property for job_id: ${jobId}, fixing...`);
                      firstElement.data = ensureIsArray(firstElement.data);
                    }
                  }
                }
                
                logging.debug(
                  `Successfully fetched cached data for job_id: ${jobId}, ` +
                  `type: array, length: ${data.length}, ` +
                  `first element keys: ${data.length > 0 && typeof data[0] === 'object' ? Object.keys(data[0]).join(', ') : 'N/A'}`
                );
                // Clear all timeouts before resolving
                clearAllTimeouts();
                resolve(data);
              } catch (dataError) {
                // If data processing fails, log and reject with a helpful error
                logging.error(
                  `Error processing data structure for job_id: ${jobId}: ${dataError}. ` +
                  `Data type: ${typeof data}, isArray: ${Array.isArray(data)}, ` +
                  `data sample: ${JSON.stringify(data).substring(0, 200)}`
                );
                reject(new Error(`Failed to process data structure: ${dataError.message}`));
              }
            } else {
              logging.error(`Failed to fetch cached data for job_id: ${jobId}, status: ${status}`);
              reject(data);
            }
          } catch (error) {
            logging.error(`Error fetching cached data for job_id: ${jobId}:`, error);
            reject(error);
          }
          break;
        }
        case JOB_STATUS.ERROR: {
          logging.error(`Job ${jobId} failed with error`);
          // Clear all timeouts for final state
          clearAllTimeouts();
          const err = parseErrorJson(asyncEvent);
          reject(err);
          break;
        }
        case JOB_STATUS.RUNNING: {
          logging.debug(`Job ${jobId} is RUNNING, waiting for completion...`);
          // Don't remove listener for RUNNING state - keep waiting for DONE/ERROR
          // Timeout is already re-set in listener function above via setOverallTimeout()
          return; // Don't remove listener yet - keep waiting for final state
        }
        default: {
          logging.debug(`Received event for job_id: ${jobId} with status: ${asyncEvent.status} (waiting for done/error)`);
          // Don't remove listener for non-final states - keep waiting
          // Timeout is already re-set in listener function above via setOverallTimeout()
          return; // Don't remove listener yet - keep waiting for final state
        }
      }
      // Only remove listener for final states (DONE or ERROR)
      // Clear all timeouts for final states
      clearAllTimeouts();
      removeListener(jobId);
    };
    
    // CRITICAL: Register listener IMMEDIATELY to avoid race condition
    // Events might arrive before the listener is registered, so we need to:
    // 1. Check for buffered events first (events that arrived before listener registration)
    // 2. Register the listener
    // 3. Process any buffered events immediately
    // 4. Also check API for any missed events
    
    // Step 1: Check for buffered events (events that arrived before listener registration)
    const bufferedEvents = eventBuffer.get(jobId);
    if (bufferedEvents && bufferedEvents.length > 0) {
      logging.debug(
        `Found ${bufferedEvents.length} buffered event(s) for job_id: ${jobId}, ` +
        `processing immediately. Statuses: ${bufferedEvents.map((e: AsyncEvent) => e.status).join(', ')}`
      );
      // Register listener FIRST before processing events
      addListener(jobId, listener);
      // Process the most recent buffered event (should be the final state)
      const latestBufferedEvent = bufferedEvents[bufferedEvents.length - 1];
      // Clear buffer before processing to avoid duplicate processing
      eventBuffer.delete(jobId);
      // Process immediately - this will call the listener synchronously
      try {
        // Call listener directly instead of going through processEvents to avoid retry logic
        listener(latestBufferedEvent);
      } catch (err) {
        logging.error(`Error processing buffered event for job_id: ${jobId}:`, err);
        // If processing fails, re-add to buffer and let normal flow handle it
        eventBuffer.set(jobId, [latestBufferedEvent]);
      }
      return; // Exit early - buffered event has been processed
    }
    
    // Step 2: Register listener
    addListener(jobId, listener);
    logging.debug(`Listener registered for job_id: ${jobId}, waiting for events...`);
    
    // Start polling immediately if not already started (for faster event detection)
    startPollingIfNeeded();
    
    // Step 3: Check API for any missed events (non-blocking, fire and forget)
    // This is a backup check - polling/WebSocket should handle most events
    // Don't block the promise resolution waiting for this
    (async () => {
      try {
        logging.debug(`Checking API for existing events for job_id: ${jobId} (non-blocking)`);
        // Check recent events from API (without last_id to catch missed events)
        const response = await fetchEvents({});
        const events = response?.result || [];
        if (events?.length) {
          // Filter events for this specific job_id
          const jobEvents = events.filter((e: AsyncEvent) => e.job_id === jobId);
          if (jobEvents.length > 0) {
            logging.debug(
              `Found ${jobEvents.length} existing event(s) from API for job_id: ${jobId}, ` +
              `processing. Statuses: ${jobEvents.map((e: AsyncEvent) => e.status).join(', ')}`
            );
            // Process the most recent event for this job_id (in case there are multiple)
            const latestEvent = jobEvents[jobEvents.length - 1];
            await processEvents([latestEvent]);
          }
        }
      } catch (err) {
        // Silently ignore - polling/WebSocket will catch up
        logging.debug(`API check failed for job_id: ${jobId} (non-critical):`, err);
      }
    })(); // Fire and forget - don't await
  });

const fetchEvents = makeApi<
  { last_id?: string | null },
  { result: AsyncEvent[]; latest_id?: string | null }
>({
  method: 'GET',
  endpoint: POLLING_URL,
});

const setLastId = (asyncEvent: AsyncEvent) => {
  lastReceivedEventId = asyncEvent.id;
  try {
    localStorage.setItem(LOCALSTORAGE_KEY, lastReceivedEventId as string);
  } catch (err) {
    logging.warn('Error saving event Id to localStorage', err);
  }
};

export const processEvents = async (events: AsyncEvent[]) => {
  if (!events || events.length === 0) {
    return;
  }
  
  logging.debug(`Processing ${events.length} async event(s)`);
  
  events.forEach((asyncEvent: AsyncEvent) => {
    const jobId = asyncEvent.job_id;
    const status = asyncEvent.status;
    logging.debug(`Processing event for job_id: ${jobId}, status: ${status}`);
    
    const listener = listenersByJobId[jobId];
    if (listener) {
      logging.debug(`Found listener for job_id: ${jobId}, calling listener with status: ${status}`);
      try {
        listener(asyncEvent);
        delete retriesByJobId[jobId];
        // Clear any buffered events for this job_id since we've processed it
        eventBuffer.delete(jobId);
        logging.debug(`Successfully processed event for job_id: ${jobId}`);
      } catch (error) {
        logging.error(`Error in listener for job_id ${jobId}:`, error);
      }
    } else {
      // CRITICAL: Buffer the event for later processing when listener is registered
      // This handles the race condition where events arrive before listeners are registered
      if (!eventBuffer.has(jobId)) {
        eventBuffer.set(jobId, []);
      }
      const buffer = eventBuffer.get(jobId)!;
      
      // Only buffer if we don't already have a "done" or "error" event
      // (those are the final states we care about)
      const hasFinalState = buffer.some(e => e.status === JOB_STATUS.DONE || e.status === JOB_STATUS.ERROR);
      if (!hasFinalState || status === JOB_STATUS.DONE || status === JOB_STATUS.ERROR) {
        // Keep only the most recent event if buffer is full
        if (buffer.length >= MAX_BUFFER_SIZE) {
          buffer.shift(); // Remove oldest event
        }
        buffer.push(asyncEvent);
        logging.debug(
          `Buffered event for job_id: ${jobId}, status: ${status}. ` +
          `Buffer size: ${buffer.length}/${MAX_BUFFER_SIZE} (listener will process when registered)`
        );
      }
      
      // Don't retry if event is buffered - it will be processed when listener is registered
      // The retry mechanism is only needed if buffering fails or listener never registers
      // Since we're buffering, we can skip retries to reduce noise
      if (!retriesByJobId[jobId]) {
        retriesByJobId[jobId] = 0;
      }
      retriesByJobId[jobId] += 1;

      // Only log at debug level - this is expected behavior in race conditions
      logging.debug(
        `No listener found for job_id: ${jobId}, status: ${status}. ` +
        `Event buffered (will process when listener registers). ` +
        `Retry count: ${retriesByJobId[jobId]}`
      );

      // Only retry a few times as a safety net, but don't spam warnings
      // Events are buffered and will be processed when listener registers
      if (retriesByJobId[jobId] <= 3) {
        setTimeout(() => {
          // Only retry if listener still doesn't exist and event isn't already processed
          if (!listenersByJobId[jobId] && eventBuffer.has(jobId)) {
            processEvents([asyncEvent]);
          } else {
            // Listener was registered or event was processed, clean up
            delete retriesByJobId[jobId];
          }
        }, RETRY_DELAY * retriesByJobId[jobId]);
      } else {
        // After a few retries, stop retrying - event is buffered and will be processed
        delete retriesByJobId[jobId];
        logging.debug(
          `Stopped retrying for job_id: ${jobId} (event buffered, will process when listener registers). ` +
          `Status: ${status}`
        );
      }
    }
    setLastId(asyncEvent);
  });
};

const loadEventsFromApi = async () => {
  const eventArgs = lastReceivedEventId ? { last_id: lastReceivedEventId } : {};
  const activeListeners = Object.keys(listenersByJobId).length;
  
  if (activeListeners > 0) {
    try {
      logging.debug(
        `Polling for async events (${activeListeners} active listener(s), ` +
        `last_id: ${lastReceivedEventId || 'none'})`
      );
      const response = await fetchEvents(eventArgs);
      const events = response?.result || [];
      const latestId = response?.latest_id;
      
      // CRITICAL: Log event details to verify events are being received from KVRocks
      if (events?.length) {
        const eventStatuses = events.map(e => e?.status).filter(Boolean);
        const eventJobIds = events.map(e => e?.job_id).filter(Boolean);
        logging.debug(
          `Received ${events.length} event(s) from polling: ` +
          `statuses=[${eventStatuses.join(', ')}], ` +
          `job_ids=[${eventJobIds.join(', ')}], ` +
          `latest_id=${latestId || 'none'}`
        );
        await processEvents(events);
        
        // CRITICAL: Update lastReceivedEventId with the latest event ID from response
        // This prevents infinite polling with the same last_id
        if (latestId) {
          lastReceivedEventId = latestId;
          try {
            localStorage.setItem(LOCALSTORAGE_KEY, latestId);
          } catch (err) {
            logging.warn('Error saving latest event Id to localStorage', err);
          }
        } else if (events.length > 0) {
          // Fallback: use the last event's ID if latest_id not provided
          const lastEvent = events[events.length - 1];
          if (lastEvent?.id) {
            lastReceivedEventId = lastEvent.id;
            try {
              localStorage.setItem(LOCALSTORAGE_KEY, lastEvent.id);
            } catch (err) {
              logging.warn('Error saving event Id to localStorage', err);
            }
          }
        }
      } else {
        logging.debug('No new events from polling');
      }
    } catch (err) {
      logging.warn('Error polling for async events:', err);
    }
  } else {
    logging.debug('No active listeners, skipping event polling');
    // Stop polling if no active listeners
    if (pollingTimeoutId) {
      clearTimeout(pollingTimeoutId);
      pollingTimeoutId = 0;
    }
    return;
  }

  // Continue polling if:
  // 1. Transport is explicitly set to polling, OR
  // 2. There are active listeners (even if WebSocket is configured, use polling as backup)
  // This ensures events are received even if WebSocket fails or is slow
  // CRITICAL: Only poll if there are active listeners to prevent infinite polling
  if (transport === TRANSPORT_POLLING || activeListeners > 0) {
    pollingTimeoutId = window.setTimeout(loadEventsFromApi, pollingDelayMs);
  } else {
    // Stop polling if no active listeners and not using polling transport
    if (pollingTimeoutId) {
      clearTimeout(pollingTimeoutId);
      pollingTimeoutId = 0;
    }
  }
};

// Start polling immediately when listeners are active (don't wait for first timeout)
const startPollingIfNeeded = () => {
  const activeListeners = Object.keys(listenersByJobId).length;
  // Start polling immediately if we have listeners and polling isn't already scheduled
  // This ensures faster event detection compared to waiting for the first timeout
  if (activeListeners > 0 && (transport === TRANSPORT_POLLING || transport === TRANSPORT_WS)) {
    // Clear any existing timeout to restart with immediate poll
    if (pollingTimeoutId) {
      clearTimeout(pollingTimeoutId);
      pollingTimeoutId = 0;
    }
    // Start polling immediately instead of waiting for the delay
    loadEventsFromApi();
  }
};

const wsConnectMaxRetries = 6;
const wsConnectErrorDelay = 2500;
let wsConnectRetries = 0;
let wsConnectTimeout: any;
let ws: WebSocket;

const wsConnect = (): void => {
  let url = config.GLOBAL_ASYNC_QUERIES_WEBSOCKET_URL || '';
  
  // Log WebSocket connection attempt
  if (!url) {
    logging.warn('GLOBAL_ASYNC_QUERIES_WEBSOCKET_URL is not configured, falling back to HTTP polling');
    loadEventsFromApi();
    return;
  }
  
  // WebSocket server now supports both /insights and / paths
  // Keep the URL as configured (should already have /insights if needed)
  try {
    const urlObj = new URL(url, window.location.href);
    
    // CRITICAL: If URL doesn't have a protocol, use window.location.protocol
    if (!urlObj.protocol || urlObj.protocol === ':') {
      urlObj.protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    }
    
    // CRITICAL: If URL doesn't have a host, use window.location.hostname
    if (!urlObj.hostname || urlObj.hostname === '') {
      urlObj.hostname = window.location.hostname;
    }
    
    // CRITICAL: If URL doesn't have a port and we're not using default ports, preserve original port
    // For wss://, default port is 443; for ws://, default port is 80
    if (!urlObj.port) {
      const defaultPort = urlObj.protocol === 'wss:' ? '443' : '80';
      // Only add port if window.location.port exists and is not default
      if (window.location.port && window.location.port !== defaultPort && window.location.port !== '') {
        urlObj.port = window.location.port;
      }
    }
    
    // Ensure /insights path is present
    if (!urlObj.pathname.startsWith('/insights')) {
      urlObj.pathname = '/insights' + (urlObj.pathname === '/' ? '' : urlObj.pathname);
    }
    
    // Remove trailing slash from path (but keep query params)
    if (urlObj.pathname.endsWith('/') && urlObj.pathname !== '/') {
      urlObj.pathname = urlObj.pathname.slice(0, -1);
    }
    
    url = urlObj.toString();
  } catch (e) {
    logging.error(`Failed to parse WebSocket URL: ${url}, error: ${e}`);
    // Fallback: try to construct URL manually
    const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    const hostname = window.location.hostname;
    const port = window.location.port ? `:${window.location.port}` : '';
    url = `${protocol}//${hostname}${port}/insights`;
    logging.warn(`Using fallback WebSocket URL: ${url}`);
  }
  
  if (lastReceivedEventId) {
    url += url.includes('?') ? '&' : '?';
    url += `last_id=${lastReceivedEventId}`;
  }
  
  logging.info(`Attempting WebSocket connection to: ${url}`);
  
  // Create WebSocket connection
  try {
    ws = new WebSocket(url);
  } catch (err) {
    logging.error(`Failed to create WebSocket connection: ${err}, falling back to HTTP polling`);
    loadEventsFromApi();
    return;
  }

  ws.addEventListener('open', () => {
    // Log successful WebSocket connection
    logging.info(`WebSocket connected successfully: ${url}`);
    clearTimeout(wsConnectTimeout);
    wsConnectRetries = 0;
  });

  ws.addEventListener('close', (event) => {
    // Log close events for debugging
    logging.warn(`WebSocket closed: code=${event.code}, reason=${event.reason || 'none'}, wasClean=${event.wasClean}, URL: ${url}`);
    wsConnectTimeout = setTimeout(() => {
      wsConnectRetries += 1;
      if (wsConnectRetries <= wsConnectMaxRetries) {
        logging.debug(`Retrying WebSocket connection (attempt ${wsConnectRetries}/${wsConnectMaxRetries})...`);
        wsConnect();
      } else {
        logging.warn(`WebSocket connection failed after ${wsConnectMaxRetries} retries, falling back to HTTP polling`);
        loadEventsFromApi();
      }
    }, wsConnectErrorDelay);
  });

  ws.addEventListener('error', (event) => {
    // Log WebSocket errors for debugging
    logging.error(`WebSocket connection error: ${event.type || 'unknown error'}, URL: ${url}, readyState: ${ws.readyState}`);
    // https://developer.mozilla.org/en-US/docs/Web/API/WebSocket/readyState
    if (ws.readyState < 2) ws.close();
    // Immediately start polling as backup when WebSocket has errors
    // This ensures events are received even if WebSocket fails
    if (Object.keys(listenersByJobId).length > 0) {
      logging.warn('Falling back to HTTP polling due to WebSocket error');
      loadEventsFromApi();
    }
  });

  ws.addEventListener('message', async event => {
    let events: AsyncEvent[] = [];
    try {
      const data = JSON.parse(event.data);
      
      // WebSocket server sends single event objects: { id, channel_id, job_id, status, ... }
      // Wrap in array for processEvents which expects an array
      if (data.id || data.job_id) {
        // Single event object
        events = [data];
      } else if (Array.isArray(data)) {
        // Array of events (shouldn't happen but handle it)
        events = data;
      } else if (data.result && Array.isArray(data.result)) {
        // Handle format: { result: [...] }
        events = data.result;
      } else {
        logging.warn(`Unexpected WebSocket message format: ${JSON.stringify(data).substring(0, 200)}`);
        return;
      }
      
      if (events.length > 0) {
        logging.debug(`Received ${events.length} event(s) via WebSocket`);
        await processEvents(events);
        
        // Update lastReceivedEventId with the latest event ID
        const latestEvent = events[events.length - 1];
        if (latestEvent?.id) {
          lastReceivedEventId = latestEvent.id;
          try {
            localStorage.setItem(LOCALSTORAGE_KEY, latestEvent.id);
          } catch (err) {
            logging.warn('Error saving WebSocket event Id to localStorage', err);
          }
        }
      }
    } catch (err) {
      logging.error(`Error processing WebSocket message: ${err}, data: ${typeof event.data === 'string' ? event.data.substring(0, 200) : 'non-string data'}`);
    }
  });
};

export const init = (appConfig?: AppConfig) => {
  if (!isFeatureEnabled(FeatureFlag.GlobalAsyncQueries)) return;
  if (pollingTimeoutId) clearTimeout(pollingTimeoutId);

  listenersByJobId = {};
  retriesByJobId = {};
  lastReceivedEventId = null;

  config = appConfig || getBootstrapData().common.conf;
  transport = config.GLOBAL_ASYNC_QUERIES_TRANSPORT || TRANSPORT_POLLING;
  // Reduced default polling delay from 500ms to 200ms for faster event detection
  // This makes async queries feel more responsive
  pollingDelayMs = config.GLOBAL_ASYNC_QUERIES_POLLING_DELAY || 200;
  
  // Read timeout values from config (set via environment variables)
  ASYNC_QUERY_TIMEOUT_MS = config.GLOBAL_ASYNC_QUERIES_TIMEOUT_MS || 60000; // Default: 60 seconds
  NO_ACTIVITY_TIMEOUT_MS = config.GLOBAL_ASYNC_QUERIES_NO_ACTIVITY_TIMEOUT_MS || 30000; // Default: 30 seconds
  
  logging.debug(
    `Async query timeouts configured: ` +
    `overall=${ASYNC_QUERY_TIMEOUT_MS}ms, ` +
    `no_activity=${NO_ACTIVITY_TIMEOUT_MS}ms`
  );

  try {
    lastReceivedEventId = localStorage.getItem(LOCALSTORAGE_KEY);
  } catch (err) {
    logging.warn('Failed to fetch last event Id from localStorage');
  }

  if (transport === TRANSPORT_POLLING) {
    loadEventsFromApi();
  }
  if (transport === TRANSPORT_WS) {
    wsConnect();
    // Polling will start automatically when listeners are registered (in loadEventsFromApi)
    // This ensures events are received even if WebSocket connection fails or is slow
  }
};

init();
