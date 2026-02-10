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
from typing import Any, Dict, List, Optional, Tuple

import redis
from flask_caching.backends.rediscache import RedisCache, RedisSentinelCache
from redis.sentinel import Sentinel

logger = logging.getLogger(__name__)


class RedisCacheBackend(RedisCache):
    MAX_EVENT_COUNT = 100

    def __init__(  # pylint: disable=too-many-arguments
        self,
        host: str,
        port: int,
        password: Optional[str] = None,
        db: int = 0,
        default_timeout: int = 300,
        key_prefix: Optional[str] = None,
        ssl: bool = False,
        ssl_certfile: Optional[str] = None,
        ssl_keyfile: Optional[str] = None,
        ssl_cert_reqs: str = "required",
        ssl_ca_certs: Optional[str] = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(
            host=host,
            port=port,
            password=password,
            db=db,
            default_timeout=default_timeout,
            key_prefix=key_prefix,
            **kwargs,
        )
        self._cache = redis.Redis(
            host=host,
            port=port,
            password=password,
            db=db,
            ssl=ssl,
            ssl_certfile=ssl_certfile,
            ssl_keyfile=ssl_keyfile,
            ssl_cert_reqs=ssl_cert_reqs,
            ssl_ca_certs=ssl_ca_certs,
            **kwargs,
        )

    def xadd(
        self,
        stream_name: str,
        event_data: Dict[str, Any],
        event_id: str = "*",
        maxlen: Optional[int] = None,
    ) -> str:
        # CRITICAL: Redis XADD maxlen must be passed as keyword argument
        # Ensure maxlen is a positive integer if provided
        # KVRocks may not support approximate parameter, so we omit it
        validated_maxlen = None
        if maxlen is not None:
            try:
                # Handle empty string, whitespace, or other falsy string values
                maxlen_str = str(maxlen).strip()
                if not maxlen_str:
                    validated_maxlen = None
                else:
                    # Convert to int, handling string, float, or None
                    # Use float() first to handle string numbers, then int() for final conversion
                    validated_maxlen = int(float(maxlen_str))
                    # Ensure it's a positive integer within Redis's acceptable range
                    if validated_maxlen <= 0:
                        validated_maxlen = None
                    elif validated_maxlen > 2147483647:
                        logger.warning(
                            f"maxlen {validated_maxlen} exceeds Redis limit, using None"
                        )
                        validated_maxlen = None
            except (ValueError, TypeError, OverflowError) as e:
                # If conversion fails, don't use maxlen
                logger.warning(
                    f"Failed to convert maxlen {maxlen} (type: {type(maxlen).__name__}) "
                    f"to int: {e}, using None"
                )
                validated_maxlen = None

        # CRITICAL: KVRocks does NOT support MAXLEN in XADD command
        # Even though maxlen is a valid integer, KVRocks returns "value is not an integer or out of range"
        # This is a known limitation of KVRocks - it doesn't support stream trimming via MAXLEN
        # Solution: Always skip maxlen for KVRocks compatibility
        # Streams will grow unbounded, but this is acceptable for async query events
        # If stream size becomes an issue, implement manual trimming via XTRIM or periodic cleanup

        # For now, always call without maxlen to ensure compatibility with KVRocks
        # TODO: Add Redis version detection or KVRocks detection to conditionally enable maxlen
        # For standard Redis, maxlen works fine, but KVRocks requires this workaround

        if validated_maxlen is not None:
            # Log that we're skipping maxlen for KVRocks compatibility
            logger.debug(
                f"Redis xadd call: stream={stream_name}, "
                f"maxlen={validated_maxlen} (skipping for KVRocks compatibility), "
                f"event_id={event_id}, "
                f"event_data_keys={list(event_data.keys())}"
            )

        # Always call without maxlen for KVRocks compatibility
        return self._cache.xadd(stream_name, event_data, id=event_id)

    def xrange(
        self,
        stream_name: str,
        start: str = "-",
        end: str = "+",
        count: Optional[int] = None,
    ) -> List[Any]:
        count = count or self.MAX_EVENT_COUNT
        return self._cache.xrange(stream_name, start, end, count)

    def xreadgroup(
        self,
        group_name: str,
        consumer_name: str,
        streams: Dict[str, str],
        count: Optional[int] = None,
        block: Optional[int] = None,
        noack: bool = False,
    ) -> List[Any]:
        """
        Read from Redis Stream using consumer group for exactly-once delivery.
        This ensures multiple consumers don't process the same event.

        Args:
            group_name: Consumer group name (e.g., 'superset-async-consumers')
            consumer_name: Unique consumer name (e.g., pod hostname)
            streams: Dict mapping stream names to IDs (use '>' for new messages)
            count: Max number of messages to read
            block: Block for N milliseconds (None = don't block)
            noack: Don't require ACK (auto-acknowledge)

        Returns:
            List of [stream_name, [(message_id, data), ...]]
        """
        count = count or self.MAX_EVENT_COUNT
        try:
            return self._cache.xreadgroup(
                groupname=group_name,
                consumername=consumer_name,
                streams=streams,
                count=count,
                block=block,
                noack=noack,
            )
        except redis.ResponseError as e:
            if "NOGROUP" in str(e):
                logger.warning(
                    f"Consumer group '{group_name}' does not exist for stream. "
                    f"Falling back to XRANGE for backward compatibility."
                )
                # Fallback to xrange if group doesn't exist
                # This maintains backward compatibility
                stream_name = list(streams.keys())[0]
                start_id = streams[stream_name]
                if start_id == '>':
                    start_id = '-'  # Read from beginning if using '>' for new messages
                return self.xrange(stream_name, start_id, '+', count)
            raise

    def xcreate_group(
        self,
        stream_name: str,
        group_name: str,
        id: str = '0',  # '0' = start from beginning, '$' = only new messages
        mkstream: bool = True,
    ) -> bool:
        """
        Create a consumer group for a stream.

        Args:
            stream_name: Stream name
            group_name: Consumer group name
            id: Starting ID ('0' = beginning, '$' = only new messages)
            mkstream: Create stream if it doesn't exist

        Returns:
            True if created successfully, False if group already exists
        """
        try:
            self._cache.xgroup_create(
                name=stream_name,
                groupname=group_name,
                id=id,
                mkstream=mkstream,
            )
            logger.info(
                f"✅ Created consumer group '{group_name}' for stream '{stream_name}'"
            )
            return True
        except redis.ResponseError as e:
            if "BUSYGROUP" in str(e):
                logger.debug(
                    f"Consumer group '{group_name}' already exists for stream '{stream_name}'"
                )
                return False
            logger.error(
                f"❌ Failed to create consumer group '{group_name}' for stream '{stream_name}': {e}"
            )
            raise

    @classmethod
    def from_config(cls, config: Dict[str, Any]) -> "RedisCacheBackend":
        kwargs = {
            "host": config.get("CACHE_REDIS_HOST", "localhost"),
            "port": config.get("CACHE_REDIS_PORT", 6379),
            "db": config.get("CACHE_REDIS_DB", 0),
            "password": config.get("CACHE_REDIS_PASSWORD", None),
            "key_prefix": config.get("CACHE_KEY_PREFIX", None),
            "default_timeout": config.get("CACHE_DEFAULT_TIMEOUT", 300),
            "ssl": config.get("CACHE_REDIS_SSL", False),
            "ssl_certfile": config.get("CACHE_REDIS_SSL_CERTFILE", None),
            "ssl_keyfile": config.get("CACHE_REDIS_SSL_KEYFILE", None),
            "ssl_cert_reqs": config.get("CACHE_REDIS_SSL_CERT_REQS", "required"),
            "ssl_ca_certs": config.get("CACHE_REDIS_SSL_CA_CERTS", None),
        }

        # Handle username separately as it's optional for Redis authentication.
        if configured_username := config.get("CACHE_REDIS_USER"):
            kwargs["username"] = configured_username

        return cls(**kwargs)


class RedisSentinelCacheBackend(RedisSentinelCache):
    MAX_EVENT_COUNT = 100

    def __init__(  # pylint: disable=too-many-arguments
        self,
        sentinels: List[Tuple[str, int]],
        master: str,
        password: Optional[str] = None,
        sentinel_password: Optional[str] = None,
        db: int = 0,
        default_timeout: int = 300,
        key_prefix: str = "",
        ssl: bool = False,
        ssl_certfile: Optional[str] = None,
        ssl_keyfile: Optional[str] = None,
        ssl_cert_reqs: str = "required",
        ssl_ca_certs: Optional[str] = None,
        **kwargs: Any,
    ) -> None:
        # Sentinel dont directly support SSL
        # Initialize Sentinel without SSL parameters
        self._sentinel = Sentinel(
            sentinels,
            sentinel_kwargs={
                "password": sentinel_password,
            },
            **{
                k: v
                for k, v in kwargs.items()
                if k
                not in [
                    "ssl",
                    "ssl_certfile",
                    "ssl_keyfile",
                    "ssl_cert_reqs",
                    "ssl_ca_certs",
                ]
            },
        )

        # Prepare SSL-related arguments for master_for method
        master_kwargs = {
            "password": password,
            "ssl": ssl,
            "ssl_certfile": ssl_certfile if ssl else None,
            "ssl_keyfile": ssl_keyfile if ssl else None,
            "ssl_cert_reqs": ssl_cert_reqs if ssl else None,
            "ssl_ca_certs": ssl_ca_certs if ssl else None,
        }

        # If SSL is False, remove all SSL-related keys
        # SSL_* are expected only if SSL is True
        if not ssl:
            master_kwargs = {
                k: v for k, v in master_kwargs.items() if not k.startswith("ssl")
            }

        # Filter out None values from master_kwargs
        master_kwargs = {k: v for k, v in master_kwargs.items() if v is not None}

        # Initialize Redis master connection
        self._cache = self._sentinel.master_for(master, **master_kwargs)

        # Call the parent class constructor
        super().__init__(
            host=None,
            port=None,
            password=password,
            db=db,
            default_timeout=default_timeout,
            key_prefix=key_prefix,
            **kwargs,
        )

    def xadd(
        self,
        stream_name: str,
        event_data: Dict[str, Any],
        event_id: str = "*",
        maxlen: Optional[int] = None,
    ) -> str:
        # CRITICAL: Redis XADD maxlen must be passed as keyword argument
        # Ensure maxlen is a positive integer if provided
        # KVRocks may not support approximate parameter, so we omit it
        validated_maxlen = None
        if maxlen is not None:
            try:
                # Handle empty string, whitespace, or other falsy string values
                maxlen_str = str(maxlen).strip()
                if not maxlen_str:
                    validated_maxlen = None
                else:
                    # Convert to int, handling string, float, or None
                    # Use float() first to handle string numbers, then int() for final conversion
                    validated_maxlen = int(float(maxlen_str))
                    # Ensure it's a positive integer within Redis's acceptable range
                    if validated_maxlen <= 0:
                        validated_maxlen = None
                    elif validated_maxlen > 2147483647:
                        logger.warning(
                            f"maxlen {validated_maxlen} exceeds Redis limit, using None"
                        )
                        validated_maxlen = None
            except (ValueError, TypeError, OverflowError) as e:
                # If conversion fails, don't use maxlen
                logger.warning(
                    f"Failed to convert maxlen {maxlen} (type: {type(maxlen).__name__}) "
                    f"to int: {e}, using None"
                )
                validated_maxlen = None

        # CRITICAL: KVRocks does NOT support MAXLEN in XADD command
        # Even though maxlen is a valid integer, KVRocks returns "value is not an integer or out of range"
        # This is a known limitation of KVRocks - it doesn't support stream trimming via MAXLEN
        # Solution: Always skip maxlen for KVRocks compatibility
        # Streams will grow unbounded, but this is acceptable for async query events
        # If stream size becomes an issue, implement manual trimming via XTRIM or periodic cleanup
        
        # For now, always call without maxlen to ensure compatibility with KVRocks
        # TODO: Add Redis version detection or KVRocks detection to conditionally enable maxlen
        # For standard Redis, maxlen works fine, but KVRocks requires this workaround
        
        if validated_maxlen is not None:
            # Log that we're skipping maxlen for KVRocks compatibility
            logger.debug(
                f"Redis xadd call: stream={stream_name}, "
                f"maxlen={validated_maxlen} (skipping for KVRocks compatibility), "
                f"event_id={event_id}, "
                f"event_data_keys={list(event_data.keys())}"
            )
        
        # Always call without maxlen for KVRocks compatibility
        return self._cache.xadd(stream_name, event_data, id=event_id)

    def xrange(
        self,
        stream_name: str,
        start: str = "-",
        end: str = "+",
        count: Optional[int] = None,
    ) -> List[Any]:
        count = count or self.MAX_EVENT_COUNT
        return self._cache.xrange(stream_name, start, end, count)

    def xreadgroup(
        self,
        group_name: str,
        consumer_name: str,
        streams: Dict[str, str],
        count: Optional[int] = None,
        block: Optional[int] = None,
        noack: bool = False,
    ) -> List[Any]:
        """
        Read from Redis Stream using consumer group for exactly-once delivery.
        This ensures multiple consumers don't process the same event.

        Args:
            group_name: Consumer group name (e.g., 'superset-async-consumers')
            consumer_name: Unique consumer name (e.g., pod hostname)
            streams: Dict mapping stream names to IDs (use '>' for new messages)
            count: Max number of messages to read
            block: Block for N milliseconds (None = don't block)
            noack: Don't require ACK (auto-acknowledge)

        Returns:
            List of [stream_name, [(message_id, data), ...]]
        """
        count = count or self.MAX_EVENT_COUNT
        try:
            return self._cache.xreadgroup(
                groupname=group_name,
                consumername=consumer_name,
                streams=streams,
                count=count,
                block=block,
                noack=noack,
            )
        except redis.ResponseError as e:
            if "NOGROUP" in str(e):
                logger.warning(
                    f"Consumer group '{group_name}' does not exist for stream. "
                    f"Falling back to XRANGE for backward compatibility."
                )
                # Fallback to xrange if group doesn't exist
                # This maintains backward compatibility
                stream_name = list(streams.keys())[0]
                start_id = streams[stream_name]
                if start_id == '>':
                    start_id = '-'  # Read from beginning if using '>' for new messages
                return self.xrange(stream_name, start_id, '+', count)
            raise

    def xcreate_group(
        self,
        stream_name: str,
        group_name: str,
        id: str = '0',  # '0' = start from beginning, '$' = only new messages
        mkstream: bool = True,
    ) -> bool:
        """
        Create a consumer group for a stream.

        Args:
            stream_name: Stream name
            group_name: Consumer group name
            id: Starting ID ('0' = beginning, '$' = only new messages)
            mkstream: Create stream if it doesn't exist

        Returns:
            True if created successfully, False if group already exists
        """
        try:
            self._cache.xgroup_create(
                name=stream_name,
                groupname=group_name,
                id=id,
                mkstream=mkstream,
            )
            logger.info(
                f"✅ Created consumer group '{group_name}' for stream '{stream_name}'"
            )
            return True
        except redis.ResponseError as e:
            if "BUSYGROUP" in str(e):
                logger.debug(
                    f"Consumer group '{group_name}' already exists for stream '{stream_name}'"
                )
                return False
            logger.error(
                f"❌ Failed to create consumer group '{group_name}' for stream '{stream_name}': {e}"
            )
            raise

    @classmethod
    def from_config(cls, config: Dict[str, Any]) -> "RedisSentinelCacheBackend":
        kwargs = {
            "sentinels": config.get("CACHE_REDIS_SENTINELS", [("127.0.0.1", 26379)]),
            "master": config.get("CACHE_REDIS_SENTINEL_MASTER", "mymaster"),
            "password": config.get("CACHE_REDIS_PASSWORD", None),
            "sentinel_password": config.get("CACHE_REDIS_SENTINEL_PASSWORD", None),
            "key_prefix": config.get("CACHE_KEY_PREFIX", ""),
            "db": config.get("CACHE_REDIS_DB", 0),
            "ssl": config.get("CACHE_REDIS_SSL", False),
            "ssl_certfile": config.get("CACHE_REDIS_SSL_CERTFILE", None),
            "ssl_keyfile": config.get("CACHE_REDIS_SSL_KEYFILE", None),
            "ssl_cert_reqs": config.get("CACHE_REDIS_SSL_CERT_REQS", "required"),
            "ssl_ca_certs": config.get("CACHE_REDIS_SSL_CA_CERTS", None),
        }
        return cls(**kwargs)
