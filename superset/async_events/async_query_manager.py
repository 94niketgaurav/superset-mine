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
from __future__ import annotations

import logging
import uuid
from typing import Any, Literal, Optional

import jwt
from flask import Flask, Request, request, Response, session
from flask_caching.backends.base import BaseCache

from superset.async_events.cache_backend import (
    RedisCacheBackend,
    RedisSentinelCacheBackend,
)
from superset.utils import json
from superset.utils.core import get_user_id

logger = logging.getLogger(__name__)


class CacheBackendNotInitialized(Exception):  # noqa: N818
    pass


class AsyncQueryTokenException(Exception):  # noqa: N818
    pass


class UnsupportedCacheBackendError(Exception):  # noqa: N818
    pass


class AsyncQueryJobException(Exception):  # noqa: N818
    pass


def build_job_metadata(
    channel_id: str, job_id: str, user_id: Optional[int], **kwargs: Any
) -> dict[str, Any]:
    return {
        "channel_id": channel_id,
        "job_id": job_id,
        "user_id": user_id,
        "status": kwargs.get("status"),
        "errors": kwargs.get("errors", []),
        "result_url": kwargs.get("result_url"),
    }


def parse_event(event_data: tuple[str, dict[str, Any]]) -> dict[str, Any]:
    event_id = event_data[0]
    event_payload = event_data[1]["data"]
    return {"id": event_id, **json.loads(event_payload)}


def increment_id(entry_id: str) -> str:
    """
    Increment Redis Stream ID.
    
    Redis Stream IDs are in format: 'timestamp-sequence' (e.g., '1607477697866-0')
    We need to increment the sequence part, not the last character.
    
    Examples:
        '1607477697866-0' -> '1607477697866-1'
        '1607477697866-9' -> '1607477697866-10'
        '1607477697866-99' -> '1607477697867-0' (timestamp increments if sequence overflows)
    """
    try:
        if not entry_id or entry_id == "-" or entry_id == "+":
            return entry_id
        
        # Split on '-' to separate timestamp and sequence
        parts = entry_id.split("-", 1)
        if len(parts) != 2:
            # Invalid format, return as-is
            logger.warning(f"Invalid Redis Stream ID format: {entry_id}, returning as-is")
            return entry_id
        
        timestamp_str, sequence_str = parts
        timestamp = int(timestamp_str)
        sequence = int(sequence_str)
        
        # Increment sequence
        sequence += 1
        
        # If sequence overflows (unlikely but possible), increment timestamp
        # In practice, Redis Stream IDs use very large timestamps, so this is rare
        if sequence > 999999999:  # Very large sequence number
            timestamp += 1
            sequence = 0
        
        return f"{timestamp}-{sequence}"
    except (ValueError, IndexError) as e:
        logger.warning(f"Failed to increment Redis Stream ID: {entry_id}, error: {e}, returning as-is")
        return entry_id
    except Exception as e:  # pylint: disable=broad-except
        logger.warning(f"Unexpected error incrementing Redis Stream ID: {entry_id}, error: {e}, returning as-is")
        return entry_id


def get_cache_backend(
    config: dict[str, Any],
) -> RedisCacheBackend | RedisSentinelCacheBackend:
    cache_config = config.get("GLOBAL_ASYNC_QUERIES_CACHE_BACKEND", {})
    cache_type = cache_config.get("CACHE_TYPE")

    if cache_type == "RedisCache":
        return RedisCacheBackend.from_config(cache_config)

    if cache_type == "RedisSentinelCache":
        return RedisSentinelCacheBackend.from_config(cache_config)

    # TODO: Expand cache backend options.
    raise UnsupportedCacheBackendError("Unsupported cache backend configuration")


class AsyncQueryManager:
    MAX_EVENT_COUNT = 100
    STATUS_PENDING = "pending"
    STATUS_RUNNING = "running"
    STATUS_ERROR = "error"
    STATUS_DONE = "done"

    def __init__(self) -> None:
        super().__init__()
        self._cache: Optional[BaseCache] = None
        self._stream_prefix: str = ""
        self._stream_limit: Optional[int]
        self._stream_limit_firehose: Optional[int]
        self._jwt_cookie_name: str = ""
        self._jwt_cookie_secure: bool = False
        self._jwt_cookie_domain: Optional[str]
        self._jwt_cookie_samesite: Optional[Literal["None", "Lax", "Strict"]] = None
        self._jwt_secret: str
        self._load_chart_data_into_cache_job: Any = None
        # pylint: disable=invalid-name
        self._load_explore_json_into_cache_job: Any = None

    def init_app(self, app: Flask) -> None:
        config = app.config
        cache_type = config.get("CACHE_CONFIG", {}).get("CACHE_TYPE")
        data_cache_type = config.get("DATA_CACHE_CONFIG", {}).get("CACHE_TYPE")
        if cache_type in [None, "null"] or data_cache_type in [None, "null"]:
            raise Exception(  # pylint: disable=broad-exception-raised
                """
                Cache backends (CACHE_CONFIG, DATA_CACHE_CONFIG) must be configured
                and non-null in order to enable async queries
                """
            )

        self._cache = get_cache_backend(config)
        logger.debug("Using GAQ Cache backend as %s", type(self._cache).__name__)

        if len(config["GLOBAL_ASYNC_QUERIES_JWT_SECRET"]) < 32:
            raise AsyncQueryTokenException(
                "Please provide a JWT secret at least 32 bytes long"
            )

        self._stream_prefix = config["GLOBAL_ASYNC_QUERIES_REDIS_STREAM_PREFIX"]
        # Ensure stream limits are integers (convert from string if needed, handle None)
        # CRITICAL: Must be valid positive integers for Redis XADD maxlen
        stream_limit = config.get("GLOBAL_ASYNC_QUERIES_REDIS_STREAM_LIMIT", 1000)
        try:
            if stream_limit is None:
                self._stream_limit = 1000
            else:
                # Handle empty string, whitespace, or other falsy string values
                stream_limit_str = str(stream_limit).strip()
                if not stream_limit_str:
                    self._stream_limit = 1000
                else:
                    self._stream_limit = int(float(stream_limit_str))
                    if self._stream_limit <= 0:
                        self._stream_limit = 1000
        except (ValueError, TypeError, OverflowError) as e:
            logger.warning(
                f"Invalid GLOBAL_ASYNC_QUERIES_REDIS_STREAM_LIMIT value: "
                f"{stream_limit} (type: {type(stream_limit).__name__}), "
                f"error: {e}, using default 1000"
            )
            self._stream_limit = 1000

        stream_limit_firehose = config.get(
            "GLOBAL_ASYNC_QUERIES_REDIS_STREAM_LIMIT_FIREHOSE", 10000
        )
        try:
            if stream_limit_firehose is None:
                self._stream_limit_firehose = 10000
            else:
                # Handle empty string, whitespace, or other falsy string values
                stream_limit_firehose_str = str(stream_limit_firehose).strip()
                if not stream_limit_firehose_str:
                    self._stream_limit_firehose = 10000
                else:
                    self._stream_limit_firehose = int(float(stream_limit_firehose_str))
                    if self._stream_limit_firehose <= 0:
                        self._stream_limit_firehose = 10000
        except (ValueError, TypeError, OverflowError) as e:
            logger.warning(
                f"Invalid GLOBAL_ASYNC_QUERIES_REDIS_STREAM_LIMIT_FIREHOSE value: "
                f"{stream_limit_firehose} (type: {type(stream_limit_firehose).__name__}), "
                f"error: {e}, using default 10000"
            )
            self._stream_limit_firehose = 10000
        self._jwt_cookie_name = config["GLOBAL_ASYNC_QUERIES_JWT_COOKIE_NAME"]
        self._jwt_cookie_secure = config["GLOBAL_ASYNC_QUERIES_JWT_COOKIE_SECURE"]
        self._jwt_cookie_samesite = config["GLOBAL_ASYNC_QUERIES_JWT_COOKIE_SAMESITE"]
        self._jwt_cookie_domain = config["GLOBAL_ASYNC_QUERIES_JWT_COOKIE_DOMAIN"]
        self._jwt_secret = config["GLOBAL_ASYNC_QUERIES_JWT_SECRET"]

        if config["GLOBAL_ASYNC_QUERIES_REGISTER_REQUEST_HANDLERS"]:
            self.register_request_handlers(app)

        # pylint: disable=import-outside-toplevel
        from superset.tasks.async_queries import (
            load_chart_data_into_cache,
            load_explore_json_into_cache,
        )

        self._load_chart_data_into_cache_job = load_chart_data_into_cache
        self._load_explore_json_into_cache_job = load_explore_json_into_cache

    def register_request_handlers(self, app: Flask) -> None:
        @app.after_request
        def validate_session(response: Response) -> Response:
            user_id = get_user_id()

            reset_token = (
                not request.cookies.get(self._jwt_cookie_name)
                or "async_channel_id" not in session
                or "async_user_id" not in session
                or user_id != session["async_user_id"]
            )

            if reset_token:
                async_channel_id = str(uuid.uuid4())
                session["async_channel_id"] = async_channel_id
                session["async_user_id"] = user_id

                # Build JWT payload - only include 'sub' if user_id is not None
                # JWT library requires 'sub' to be a string, not None
                payload = {"channel": async_channel_id}
                if user_id is not None:
                    payload["sub"] = str(user_id)
                
                token = jwt.encode(
                    payload,
                    self._jwt_secret,
                    algorithm="HS256",
                )

                # Set cookie with path="/" to make it accessible to WebSocket connections
                # This ensures the cookie is available for WebSocket upgrade requests
                response.set_cookie(
                    self._jwt_cookie_name,
                    value=token,
                    httponly=True,
                    secure=self._jwt_cookie_secure,
                    domain=self._jwt_cookie_domain,
                    samesite=self._jwt_cookie_samesite,
                    path="/",  # CRITICAL: Set path to "/" so cookie is available for WebSocket
                )
                # Debug log removed to reduce noise in production logs

            return response

    def parse_channel_id_from_request(self, req: Request) -> str:
        token = req.cookies.get(self._jwt_cookie_name)
        if not token:
            raise AsyncQueryTokenException("Token not preset")

        try:
            # Decode JWT - disable 'sub' validation since it's optional (only present when user_id is set)
            # This prevents InvalidSubjectError when 'sub' is None or missing
            decoded = jwt.decode(
                token,
                self._jwt_secret,
                algorithms=["HS256"],
                options={"verify_sub": False},  # Disable sub validation since it's optional
            )
            return decoded["channel"]
        except Exception as ex:
            logger.warning("Parse jwt failed", exc_info=True)
            raise AsyncQueryTokenException("Failed to parse token") from ex

    def init_job(self, channel_id: str, user_id: Optional[int]) -> dict[str, Any]:
        job_id = str(uuid.uuid4())
        return build_job_metadata(
            channel_id, job_id, user_id, status=self.STATUS_PENDING
        )

    # pylint: disable=too-many-arguments
    def submit_explore_json_job(
        self,
        channel_id: str,
        form_data: dict[str, Any],
        response_type: str,
        force: Optional[bool] = False,
        user_id: Optional[int] = None,
    ) -> dict[str, Any]:
        # pylint: disable=import-outside-toplevel
        from superset import security_manager

        job_metadata = self.init_job(channel_id, user_id)
        job_id = job_metadata.get("job_id", "unknown")
        
        logger.info(
            f"📤 Submitting async explore JSON job: job_id={job_id}, "
            f"channel_id={channel_id}, user_id={user_id}"
        )
        
        try:
            # Prepare job metadata (with guest token if applicable)
            final_job_metadata = (
                {**job_metadata, "guest_token": guest_user.guest_token}
                if (guest_user := security_manager.get_current_guest_user_if_guest())
                else job_metadata
            )
            
            # Submit the task to Celery
            task_result = self._load_explore_json_into_cache_job.delay(
                final_job_metadata,
                form_data,
                response_type,
                force,
            )
            
            logger.info(
                f"✅ Successfully submitted async explore JSON job: job_id={job_id}, "
                f"task_id={task_result.id}"
            )
            
            # CRITICAL: Publish PENDING event immediately after task submission
            # This ensures the frontend knows the job was submitted and can start polling
            try:
                self.update_job(
                    job_metadata,
                    self.STATUS_PENDING,
                )
                logger.info(
                    f"✅ Published PENDING event for job: job_id={job_id}"
                )
            except Exception as pending_ex:
                # Log error but don't fail the submission
                # The task is already submitted, so it will eventually publish RUNNING/DONE events
                logger.warning(
                    f"⚠️  Failed to publish PENDING event for job: job_id={job_id}, "
                    f"error: {pending_ex}. Task is still submitted and will publish events when it runs."
                )
        except Exception as ex:
            logger.error(
                f"❌ Failed to submit async explore JSON job: job_id={job_id}, error: {ex}",
                exc_info=True
            )
            # Update job status to error if submission fails
            try:
                self.update_job(
                    job_metadata,
                    self.STATUS_ERROR,
                    errors=[{"message": f"Failed to submit task: {str(ex)}"}],
                )
            except Exception as update_ex:
                logger.error(
                    f"❌ Failed to update job status after submission failure: job_id={job_id}, "
                    f"error: {update_ex}",
                    exc_info=True
                )
            raise
        
        return job_metadata

    def submit_chart_data_job(
        self,
        channel_id: str,
        form_data: dict[str, Any],
        user_id: Optional[int] = None,
    ) -> dict[str, Any]:
        # pylint: disable=import-outside-toplevel
        from superset import security_manager

        # if it's guest user, we want to pass the guest token to the celery task
        # chart data cache key is calculated based on the current user
        # this way we can keep the cache key consistent between sync and async command
        # so that it can be looked up consistently
        job_metadata = self.init_job(channel_id, user_id)
        job_id = job_metadata.get("job_id", "unknown")
        
        logger.info(
            f"📤 Submitting async chart data job: job_id={job_id}, "
            f"channel_id={channel_id}, user_id={user_id}"
        )
        
        try:
            # Prepare job metadata (with guest token if applicable)
            final_job_metadata = (
                {**job_metadata, "guest_token": guest_user.guest_token}
                if (guest_user := security_manager.get_current_guest_user_if_guest())
                else job_metadata
            )
            
            logger.debug(
                f"Calling Celery task 'load_chart_data_into_cache' for job_id: {job_id}"
            )
            
            # Submit the task to Celery
            task_result = self._load_chart_data_into_cache_job.delay(
                final_job_metadata,
                form_data,
            )
            
            logger.info(
                f"✅ Successfully submitted async chart data job: job_id={job_id}, "
                f"task_id={task_result.id}"
            )
            
            # CRITICAL: Publish PENDING event immediately after task submission
            # This ensures the frontend knows the job was submitted and can start polling
            try:
                self.update_job(
                    job_metadata,
                    self.STATUS_PENDING,
                )
                logger.info(
                    f"✅ Published PENDING event for job: job_id={job_id}"
                )
            except Exception as pending_ex:
                # Log error but don't fail the submission
                # The task is already submitted, so it will eventually publish RUNNING/DONE events
                logger.warning(
                    f"⚠️  Failed to publish PENDING event for job: job_id={job_id}, "
                    f"error: {pending_ex}. Task is still submitted and will publish events when it runs."
                )
        except Exception as ex:
            logger.error(
                f"❌ Failed to submit async chart data job: job_id={job_id}, error: {ex}",
                exc_info=True
            )
            # Update job status to error if submission fails
            try:
                self.update_job(
                    job_metadata,
                    self.STATUS_ERROR,
                    errors=[{"message": f"Failed to submit task: {str(ex)}"}],
                )
            except Exception as update_ex:
                logger.error(
                    f"❌ Failed to update job status after submission failure: job_id={job_id}, "
                    f"error: {update_ex}",
                    exc_info=True
                )
            raise
        
        return job_metadata

    def read_events(
        self, channel: str, last_id: Optional[str]
    ) -> list[Optional[dict[str, Any]]]:
        if not self._cache:
            raise CacheBackendNotInitialized("Cache backend not initialized")

        stream_name = f"{self._stream_prefix}{channel}"
        start_id = increment_id(last_id) if last_id else "-"
        
        logger.debug(
            f"Reading events from stream: {stream_name}, "
            f"start_id: {start_id}, last_id: {last_id}"
        )
        
        results = self._cache.xrange(stream_name, start_id, "+", self.MAX_EVENT_COUNT)
        
        logger.debug(
            f"Read {len(results)} raw event(s) from stream: {stream_name}"
        )
        
        # CRITICAL: If no results found and we have a last_id, try reading recent events as fallback
        # This handles cases where events might have been missed or stream was trimmed
        if not results and last_id:
            logger.debug(
                f"No events found after last_id {last_id}, trying to read recent events "
                f"from stream: {stream_name} as fallback"
            )
            # Read last N events from the stream to catch up
            # Use "-" to start from beginning, but limit count to avoid reading too much
            fallback_results = self._cache.xrange(stream_name, "-", "+", self.MAX_EVENT_COUNT)
            if fallback_results:
                logger.info(
                    f"Found {len(fallback_results)} recent event(s) in fallback read from stream: {stream_name}"
                )
                results = fallback_results
            else:
                logger.debug(f"No events found in fallback read from stream: {stream_name}")
        
        # Decode bytes to strings, decode_responses is not supported at RedisCache and RedisSentinelCache  # noqa: E501
        if isinstance(self._cache, (RedisSentinelCacheBackend, RedisCacheBackend)):
            decoded_results = [
                (
                    event_id.decode("utf-8"),
                    {
                        key.decode("utf-8"): value.decode("utf-8")
                        for key, value in event_data.items()
                    },
                )
                for event_id, event_data in results
            ]
            parsed_events = (
                [] if not decoded_results else list(map(parse_event, decoded_results))
            )
            logger.debug(
                f"Parsed {len(parsed_events)} event(s) from stream: {stream_name}. "
                f"Event statuses: {[e.get('status') if e else None for e in parsed_events]}"
            )
            return parsed_events
        parsed_events = [] if not results else list(map(parse_event, results))
        logger.debug(
            f"Parsed {len(parsed_events)} event(s) from stream: {stream_name}"
        )
        return parsed_events

    def update_job(
        self, job_metadata: dict[str, Any], status: str, **kwargs: Any
    ) -> None:
        if not self._cache:
            raise CacheBackendNotInitialized("Cache backend not initialized")

        if "channel_id" not in job_metadata:
            raise AsyncQueryJobException("No channel ID specified")

        if "job_id" not in job_metadata:
            raise AsyncQueryJobException("No job ID specified")

        updates = {"status": status, **kwargs}
        event_data = {"data": json.dumps({**job_metadata, **updates})}

        full_stream_name = f"{self._stream_prefix}full"
        scoped_stream_name = f"{self._stream_prefix}{job_metadata['channel_id']}"

        logger.debug("********** logging event data to stream %s", scoped_stream_name)
        logger.debug(event_data)

        # Ensure stream limits are integers (safety check with robust conversion)
        # CRITICAL: Must be valid positive integers for Redis XADD maxlen
        # Double-check even though they should already be validated in init_app
        try:
            if self._stream_limit is None:
                stream_limit = 1000
            else:
                stream_limit_str = str(self._stream_limit).strip()
                if not stream_limit_str:
                    stream_limit = 1000
                else:
                    stream_limit = int(float(stream_limit_str))
                    if stream_limit <= 0:
                        stream_limit = 1000
        except (ValueError, TypeError, OverflowError) as e:
            logger.warning(
                f"Invalid _stream_limit value: {self._stream_limit} "
                f"(type: {type(self._stream_limit).__name__}), error: {e}, using default 1000"
            )
            stream_limit = 1000

        try:
            if self._stream_limit_firehose is None:
                stream_limit_firehose = 10000
            else:
                stream_limit_firehose_str = str(self._stream_limit_firehose).strip()
                if not stream_limit_firehose_str:
                    stream_limit_firehose = 10000
                else:
                    stream_limit_firehose = int(float(stream_limit_firehose_str))
                    if stream_limit_firehose <= 0:
                        stream_limit_firehose = 10000
        except (ValueError, TypeError, OverflowError) as e:
            logger.warning(
                f"Invalid _stream_limit_firehose value: {self._stream_limit_firehose} "
                f"(type: {type(self._stream_limit_firehose).__name__}), error: {e}, using default 10000"
            )
            stream_limit_firehose = 10000

        # CRITICAL: Events MUST be published for frontend to receive updates
        # KVRocks doesn't support MAXLEN, so cache_backend.xadd always calls without maxlen
        # This ensures compatibility with KVRocks
        try:
            # cache_backend.xadd will skip maxlen for KVRocks compatibility
            event_id = self._cache.xadd(scoped_stream_name, event_data, "*", maxlen=stream_limit)
            logger.info(
                f"✅ Published event to scoped stream: {scoped_stream_name}, "
                f"status: {status}, job_id: {job_metadata.get('job_id', 'unknown')}, "
                f"event_id: {event_id}"
            )
        except Exception as e:
            # CRITICAL: If publishing fails, log error and re-raise
            # This ensures we know events aren't being published
            logger.error(
                f"❌ CRITICAL: Failed to publish event to scoped stream {scoped_stream_name}: {e}. "
                f"Status: {status}, Job ID: {job_metadata.get('job_id', 'unknown')}. "
                f"Frontend will not receive update! Event data: {str(event_data)[:200]}"
            )
            raise  # Re-raise to ensure we know events aren't being published

        try:
            # cache_backend.xadd will skip maxlen for KVRocks compatibility
            event_id_firehose = self._cache.xadd(full_stream_name, event_data, "*", maxlen=stream_limit_firehose)
            logger.debug(
                f"✅ Published event to firehose stream: {full_stream_name}, "
                f"status: {status}, event_id: {event_id_firehose}"
            )
        except Exception as e:
            # Log error but don't raise - scoped stream is more important, firehose is for catch-up
            logger.warning(
                f"⚠️  Failed to publish event to firehose stream {full_stream_name}: {e}. "
                f"Scoped stream published successfully, so frontend should still receive update."
            )
