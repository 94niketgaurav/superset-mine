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

import copy
import dataclasses
import logging
import time
from typing import Any, cast, TYPE_CHECKING

from celery.exceptions import SoftTimeLimitExceeded
from flask import current_app, g
from flask_appbuilder.security.sqla.models import User
from marshmallow import ValidationError

from superset.charts.schemas import ChartDataQueryContextSchema
from superset.exceptions import (
    SupersetErrorException,
    SupersetErrorsException,
    SupersetVizException,
)
from superset.extensions import (
    async_query_manager,
    cache_manager,
    celery_app,
    security_manager,
)
from superset.utils.cache import generate_cache_key, set_and_log_cache
from superset.utils.core import override_user
from superset.views.utils import get_datasource_info, get_viz

if TYPE_CHECKING:
    from superset.common.query_context import QueryContext

logger = logging.getLogger(__name__)


def get_query_timeout() -> int:
    """
    Get query timeout from config.
    This function is used instead of module-level access to avoid
    'Working outside of application context' errors when the module is imported.
    """
    try:
        return current_app.config.get("SQLLAB_ASYNC_TIME_LIMIT_SEC", 600)
    except RuntimeError:
        # Fallback if no app context (shouldn't happen in tasks, but safe)
        return 600  # Default 10 minutes


def set_form_data(form_data: dict[str, Any]) -> None:
    g.form_data = form_data


def _create_query_context_from_form(form_data: dict[str, Any]) -> QueryContext:
    """
    Create the query context from the form data.

    :param form_data: The task form data
    :returns: The query context
    :raises ValidationError: If the request is incorrect
    """

    try:
        return ChartDataQueryContextSchema().load(form_data)
    except KeyError as ex:
        raise ValidationError("Request is incorrect") from ex


def _load_user_from_job_metadata(job_metadata: dict[str, Any]) -> User:
    if user_id := job_metadata.get("user_id"):
        # logged in user
        user = security_manager.get_user_by_id(user_id)
    elif guest_token := job_metadata.get("guest_token"):
        # embedded guest user
        user = security_manager.get_guest_user_from_token(guest_token)
        del job_metadata["guest_token"]
    else:
        # default to anonymous user if no user is found
        user = security_manager.get_anonymous_user()
    return user


@celery_app.task(name="load_chart_data_into_cache")
def load_chart_data_into_cache(
    job_metadata: dict[str, Any],
    form_data: dict[str, Any],
) -> None:
    # pylint: disable=import-outside-toplevel
    from superset.commands.chart.data.get_data_command import ChartDataCommand

    job_id = job_metadata.get("job_id", "unknown")
    task_start_time = time.time()
    logger.info(f"🚀 Starting async chart data task for job_id: {job_id}")

    # CRITICAL: Verify async_query_manager is initialized before using it
    # This can be None if the Flask app wasn't properly initialized in the worker
    if async_query_manager is None or not hasattr(async_query_manager, 'update_job'):
        error_msg = (
            f"❌ CRITICAL: async_query_manager is not initialized in Celery worker! "
            f"This usually means the Flask app wasn't properly initialized in this worker pod. "
            f"Check that celery_app.py calls create_app() and async_query_manager_factory.init_app() is called. "
            f"job_id: {job_id}"
        )
        logger.error(error_msg)
        raise RuntimeError(error_msg)

    # CRITICAL: Update job status to RUNNING immediately when task starts
    # This ensures frontend knows the task is actually executing
    try:
        async_query_manager.update_job(
            job_metadata,
            async_query_manager.STATUS_RUNNING,
        )
        logger.info(f"✅ Updated job status to RUNNING for job_id: {job_id}")
    except Exception as status_ex:
        logger.warning(
            f"⚠️  Failed to update job status to RUNNING for job_id: {job_id}, error: {status_ex}"
        )
        # Continue anyway - task will still run

    # Get query timeout within task (has app context)
    query_timeout = get_query_timeout()
    logger.debug(f"Query timeout: {query_timeout}s for job_id: {job_id}")

    try:
        with override_user(_load_user_from_job_metadata(job_metadata), force=False):
            try:
                logger.debug(f"Setting form_data for job_id: {job_id}")
                set_form_data(form_data)
                
                logger.debug(f"Creating query context for job_id: {job_id}")
                query_context = _create_query_context_from_form(form_data)
                
                logger.debug(f"Running ChartDataCommand for job_id: {job_id}")
                command = ChartDataCommand(query_context)
                result = command.run(cache=True)
                
                cache_key = result["cache_key"]
                result_url = f"/api/v1/chart/data/{cache_key}"
                query_duration = time.time() - task_start_time
                logger.info(
                    f"✅ Chart data query completed successfully for job_id: {job_id}, "
                    f"cache_key: {cache_key}, result_url: {result_url}, "
                    f"duration: {query_duration:.2f}s"
                )
                
                logger.debug(f"Updating job status to DONE for job_id: {job_id}")
                try:
                    # CRITICAL: Extract channel_id for logging
                    channel_id = job_metadata.get('channel_id', 'unknown')
                    async_query_manager.update_job(
                        job_metadata,
                        async_query_manager.STATUS_DONE,
                        result_url=result_url,
                    )
                    total_duration = time.time() - task_start_time
                    logger.info(
                        f"✅ Successfully updated job status to DONE for job_id: {job_id}, "
                        f"channel_id: {channel_id}, result_url: {result_url}, "
                        f"total_task_duration: {total_duration:.2f}s. "
                        f"Frontend should receive this DONE event via Redis Streams."
                    )
                except Exception as done_ex:
                    # CRITICAL: If updating DONE status fails, log full error
                    logger.error(
                        f"❌ CRITICAL: Failed to update job status to DONE for job_id: {job_id}, "
                        f"error: {done_ex}. "
                        f"This means Redis Streams (KVRocks) write failed! "
                        f"Frontend will not receive DONE status update!",
                        exc_info=True
                    )
                    raise  # Re-raise to ensure we know status updates failed
            except SoftTimeLimitExceeded as ex:
                logger.error(
                    f"⏱️  Timeout occurred while loading chart data for job_id: {job_id}, error: {ex}"
                )
                # Update job status to error on timeout
                async_query_manager.update_job(
                    job_metadata,
                    async_query_manager.STATUS_ERROR,
                    errors=[{"message": f"Query timeout after {query_timeout}s"}],
                )
                raise
            except Exception as ex:
                # TODO: QueryContext should support SIP-40 style errors
                error = str(ex.message if hasattr(ex, "message") else ex)
                errors = [{"message": error}]
                # Log error once at INFO level with error message (no full traceback to reduce noise)
                # Full traceback is available in Celery's task error logging if needed
                logger.info(
                    f"❌ Query failed for job_id: {job_id}, error: {error[:200]}"
                )
                logger.debug(f"Updating job status to ERROR for job_id: {job_id}")
                try:
                    async_query_manager.update_job(
                        job_metadata, async_query_manager.STATUS_ERROR, errors=errors
                    )
                    logger.debug(f"✅ Successfully updated job status to ERROR for job_id: {job_id}")
                except Exception as error_ex:
                    # CRITICAL: If updating ERROR status fails, log full error
                    logger.error(
                        f"❌ CRITICAL: Failed to update job status to ERROR for job_id: {job_id}, "
                        f"error: {error_ex}. "
                        f"This means Redis Streams (KVRocks) write failed! "
                        f"Frontend will not receive ERROR status update!",
                        exc_info=True
                    )
                    # Don't re-raise - we're already in error handling
                raise
    except Exception as outer_ex:
        # Catch any errors outside the user context (e.g., user loading failures)
        error = str(outer_ex.message if hasattr(outer_ex, "message") else outer_ex)
        # Log critical error at INFO level (no full traceback to reduce noise)
        # Full traceback is available in Celery's task error logging if needed
        logger.info(
            f"❌ Critical error in load_chart_data_into_cache for job_id: {job_id}, "
            f"error: {error[:200]}"
        )
        # Try to update job status even if user context failed
        try:
            async_query_manager.update_job(
                job_metadata,
                async_query_manager.STATUS_ERROR,
                errors=[{"message": f"Critical error: {error}"}],
            )
        except SoftTimeLimitExceeded as ex:
            logger.warning("A timeout occurred while loading chart data, error: %s", ex)
            raise
        except Exception as ex:
            # Extract SIP-40 style errors when available
            if isinstance(ex, SupersetErrorException):
                errors = [dataclasses.asdict(ex.error)]
            elif isinstance(ex, SupersetErrorsException):
                errors = [dataclasses.asdict(error) for error in ex.errors]
            else:
                # Fallback for non-Superset exceptions
                error = str(ex.message if hasattr(ex, "message") else ex)
                errors = [{"message": error}]
            async_query_manager.update_job(
                job_metadata, async_query_manager.STATUS_ERROR, errors=errors
            )
        raise


@celery_app.task(name="load_explore_json_into_cache")
def load_explore_json_into_cache(  # pylint: disable=too-many-locals
    job_metadata: dict[str, Any],
    form_data: dict[str, Any],
    response_type: str | None = None,
    force: bool = False,
) -> None:
    job_id = job_metadata.get("job_id", "unknown")
    logger.info(f"🚀 Starting async explore_json task for job_id: {job_id}")

    # CRITICAL: Verify async_query_manager is initialized before using it
    # This can be None if the Flask app wasn't properly initialized in the worker
    if async_query_manager is None or not hasattr(async_query_manager, 'update_job'):
        error_msg = (
            f"❌ CRITICAL: async_query_manager is not initialized in Celery worker! "
            f"This usually means the Flask app wasn't properly initialized in this worker pod. "
            f"Check that celery_app.py calls create_app() and async_query_manager_factory.init_app() is called. "
            f"job_id: {job_id}"
        )
        logger.error(error_msg)
        raise RuntimeError(error_msg)

    # CRITICAL: Update job status to RUNNING immediately when task starts
    # This ensures frontend knows the task is actually executing
    try:
        async_query_manager.update_job(
            job_metadata,
            async_query_manager.STATUS_RUNNING,
        )
        logger.info(f"✅ Updated job status to RUNNING for job_id: {job_id}")
    except Exception as status_ex:
        logger.warning(
            f"⚠️  Failed to update job status to RUNNING for job_id: {job_id}, error: {status_ex}"
        )
        # Continue anyway - task will still run

    # Get query timeout within task (has app context)
    query_timeout = get_query_timeout()
    cache_key_prefix = "ejr-"  # ejr: explore_json request

    with override_user(_load_user_from_job_metadata(job_metadata), force=False):
        try:
            set_form_data(form_data)
            datasource_id, datasource_type = get_datasource_info(None, None, form_data)

            # Perform a deep copy here so that below we can cache the original
            # value of the form_data object. This is necessary since the viz
            # objects modify the form_data object. If the modified version were
            # to be cached here, it will lead to a cache miss when clients
            # attempt to retrieve the value of the completed async query.
            original_form_data = copy.deepcopy(form_data)

            viz_obj = get_viz(
                datasource_type=cast(str, datasource_type),
                datasource_id=datasource_id,
                form_data=form_data,
                force=force,
            )
            # run query & cache results
            payload = viz_obj.get_payload()
            if viz_obj.has_error(payload):
                raise SupersetVizException(errors=payload["errors"])

            # Cache the original form_data value for async retrieval
            cache_value = {
                "form_data": original_form_data,
                "response_type": response_type,
            }
            cache_key = generate_cache_key(cache_value, cache_key_prefix)
            cache_instance = cache_manager.cache
            cache_timeout = (
                cache_instance.cache.default_timeout if cache_instance.cache else None
            )
            set_and_log_cache(
                cache_instance, cache_key, cache_value, cache_timeout=cache_timeout
            )
            result_url = f"/superset/explore_json/data/{cache_key}"
            async_query_manager.update_job(
                job_metadata,
                async_query_manager.STATUS_DONE,
                result_url=result_url,
            )
        except SoftTimeLimitExceeded as ex:
            logger.info(
                f"⏱️  Timeout occurred while loading explore json for job_id: {job_id}, "
                f"error: {ex}"
            )
            raise
        except Exception as ex:
            if isinstance(ex, SupersetVizException):
                errors = ex.errors
            else:
                error = ex.message if hasattr(ex, "message") else str(ex)
                errors = [error]  # type: ignore

            # Log error once at INFO level (no full traceback to reduce noise)
            # Full traceback is available in Celery's task error logging if needed
            error_msg = str(errors[0]) if errors else str(ex)
            logger.info(
                f"❌ Query failed for job_id: {job_id}, error: {error_msg[:200]}"
            )
            async_query_manager.update_job(
                job_metadata, async_query_manager.STATUS_ERROR, errors=errors
            )
            raise
