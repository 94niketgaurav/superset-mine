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
import logging

from flask import request, Response
from flask_appbuilder import expose
from flask_appbuilder.api import safe
from flask_appbuilder.security.decorators import permission_name, protect

from superset.async_events.async_query_manager import AsyncQueryTokenException
from superset.extensions import async_query_manager, async_query_manager_factory, event_logger
from superset.utils.core import get_user_id
from superset.views.base_api import BaseSupersetApi, statsd_metrics

logger = logging.getLogger(__name__)


class AsyncEventsRestApi(BaseSupersetApi):
    resource_name = "async_event"
    allow_browser_login = True

    @expose("/", methods=("GET",))
    @event_logger.log_this
    @protect()
    @safe
    @statsd_metrics
    @permission_name("list")
    def events(self) -> Response:
        """
        Read off of the Redis async events stream, using the user's JWT token and
        optional query params for last event received.
        ---
        get:
          summary: Read off of the Redis events stream
          description: >-
            Reads off of the Redis events stream, using the user's JWT token and
            optional query params for last event received.
          parameters:
          - in: query
            name: last_id
            description: Last ID received by the client
            schema:
                type: string
          responses:
            200:
              description: Async event results
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                        result:
                            type: array
                            items:
                              type: object
                              properties:
                                id:
                                  type: string
                                channel_id:
                                  type: string
                                job_id:
                                  type: string
                                user_id:
                                  type: integer
                                status:
                                  type: string
                                errors:
                                  type: array
                                  items:
                                    type: object
                                result_url:
                                  type: string
            401:
              $ref: '#/components/responses/401'
            500:
              $ref: '#/components/responses/500'
        """
        # CRITICAL: Check if async_query_manager is initialized
        # It's only initialized when GLOBAL_ASYNC_QUERIES feature flag is enabled
        # async_query_manager is a LocalProxy that wraps async_query_manager_factory.instance
        # Check the factory's underlying _async_query_manager directly
        if async_query_manager_factory._async_query_manager is None:
            logger.warning(
                "⚠️ Async events API called but async_query_manager is not initialized. "
                "GLOBAL_ASYNC_QUERIES feature flag may be disabled."
            )
            return self.response(
                503,
                message="Async queries are not enabled. Please enable GLOBAL_ASYNC_QUERIES feature flag.",
            )
        
        try:
            async_channel_id = async_query_manager.parse_channel_id_from_request(
                request
            )
            last_event_id = request.args.get("last_id")
            
            # Enhanced debugging for async events API
            logger.info(
                f"📡 Async events API request: channel_id={async_channel_id}, "
                f"last_id={last_event_id}, user_id={get_user_id()}"
            )
            
            events = async_query_manager.read_events(async_channel_id, last_event_id)
            
            # CRITICAL: Return the latest event ID in the response so frontend can update last_id
            # This prevents infinite polling with the same last_id
            # Always calculate latest_event_id from the actual events returned, not from last_event_id
            latest_event_id = last_event_id  # Default to last_event_id if no events
            if events and len(events) > 0:
                # Get the last event's ID (events are returned in order)
                # CRITICAL: Use the last event's ID, not the first, to ensure we advance past all received events
                latest_event = events[-1]
                if latest_event and latest_event.get("id"):
                    latest_event_id = latest_event["id"]
                    logger.debug(
                        f"📡 Calculated latest_event_id from last event: {latest_event_id} "
                        f"(was: {last_event_id})"
                    )
                else:
                    logger.warning(
                        f"⚠️  Last event has no ID: {latest_event}, using last_event_id: {last_event_id}"
                    )
                
                # CRITICAL: Log event statuses to verify events are being read from KVRocks
                event_statuses = [e.get("status") if e else None for e in events]
                event_job_ids = [e.get("job_id") if e else None for e in events]
                event_channel_ids = [e.get("channel_id") if e else None for e in events]
                
                # CRITICAL: Check for DONE events specifically
                done_events = [e for e in events if e and e.get("status") == "done"]
                if done_events:
                    done_job_ids = [e.get("job_id") for e in done_events if e]
                    logger.info(
                        f"🎯 Found {len(done_events)} DONE event(s) in response: job_ids={done_job_ids}, "
                        f"channel_id={async_channel_id}"
                    )
                
                logger.info(
                    f"📡 Async events API response: channel_id={async_channel_id}, "
                    f"events_count={len(events)}, last_id={last_event_id}, "
                    f"latest_event_id={latest_event_id}, "
                    f"event_statuses={event_statuses}, "
                    f"event_job_ids={event_job_ids}, "
                    f"event_channel_ids={event_channel_ids}"
                )
            else:
                # CRITICAL: Log when no events are returned - this helps diagnose if KVRocks read is failing
                logger.debug(
                    f"📡 Async events API response: channel_id={async_channel_id}, "
                    f"events_count=0, last_id={last_event_id}, "
                    f"latest_event_id={latest_event_id} (no new events from KVRocks)"
                )

        except AsyncQueryTokenException:
            return self.response_401()
        except AttributeError as e:
            # Handle case where async_query_manager is None or methods are not available
            logger.error(
                f"❌ AsyncQueryManager method not available: {e}. "
                "This may indicate async_query_manager was not properly initialized. "
                "GLOBAL_ASYNC_QUERIES feature flag may be disabled.",
                exc_info=True
            )
            return self.response(
                503,
                message="Async queries are not enabled. Please enable GLOBAL_ASYNC_QUERIES feature flag.",
            )

        # CRITICAL: Include latest_event_id in response so frontend can update last_id
        # This prevents infinite polling with the same last_id
        # Flask-AppBuilder's response() method accepts keyword arguments directly
        return self.response(
            200,
            result=events,
            latest_id=latest_event_id if events and len(events) > 0 else last_event_id,
        )
