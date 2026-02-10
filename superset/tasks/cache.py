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
from typing import Any, Optional, TypedDict, Union
from urllib import request
from urllib.error import URLError

from celery.beat import SchedulingError
from celery.utils.log import get_task_logger
from flask import current_app
from sqlalchemy import and_, func

from superset import db, security_manager
from superset.extensions import celery_app
from superset.models.core import Log
from superset.models.dashboard import Dashboard
from superset.models.slice import Slice
from superset.tags.models import Tag, TaggedObject
from superset.tasks.exceptions import ExecutorNotFoundError, InvalidExecutorError
from superset.tasks.utils import fetch_csrf_token, get_executor
from superset.utils import json
from superset.utils.date_parser import parse_human_datetime
from superset.utils.machine_auth import MachineAuthProvider
from superset.utils.urls import get_url_path, is_secure_url

logger = get_task_logger(__name__)
logger.setLevel(logging.INFO)


class CacheWarmupPayload(TypedDict, total=False):
    chart_id: int
    dashboard_id: int | None


class CacheWarmupTask(TypedDict):
    payload: CacheWarmupPayload
    username: str | None


def get_task(chart: Slice, dashboard: Optional[Dashboard] = None) -> CacheWarmupTask:
    """Return task for warming up a given chart/table cache."""
    executors = current_app.config["CACHE_WARMUP_EXECUTORS"]
    payload: CacheWarmupPayload = {"chart_id": chart.id}
    if dashboard:
        payload["dashboard_id"] = dashboard.id

    username: str | None
    try:
        executor = get_executor(executors, chart)
        username = executor[1]
    except (ExecutorNotFoundError, InvalidExecutorError):
        username = None

    return {"payload": payload, "username": username}


class Strategy:  # pylint: disable=too-few-public-methods
    """
    A cache warm up strategy.

    Each strategy defines a `get_tasks` method that returns a list of tasks to
    send to the `/api/v1/chart/warm_up_cache` endpoint.

    Strategies can be configured in `superset/config.py`:

        beat_schedule = {
            'cache-warmup-hourly': {
                'task': 'cache-warmup',
                'schedule': crontab(minute=1, hour='*'),  # @hourly
                'kwargs': {
                    'strategy_name': 'top_n_dashboards',
                    'top_n': 10,
                    'since': '7 days ago',
                },
            },
        }

    """

    def __init__(self) -> None:
        pass

    def get_tasks(self) -> list[CacheWarmupTask]:
        raise NotImplementedError("Subclasses must implement get_tasks!")


class DummyStrategy(Strategy):  # pylint: disable=too-few-public-methods
    """
    Warm up all charts.

    This is a dummy strategy that will fetch all charts. Can be configured by:

        beat_schedule = {
            'cache-warmup-hourly': {
                'task': 'cache-warmup',
                'schedule': crontab(minute=1, hour='*'),  # @hourly
                'kwargs': {'strategy_name': 'dummy'},
            },
        }

    """

    name = "dummy"

    def get_tasks(self) -> list[CacheWarmupTask]:
        return [get_task(chart) for chart in db.session.query(Slice).all()]


class TopNDashboardsStrategy(Strategy):  # pylint: disable=too-few-public-methods
    """
    Warm up charts in the top-n dashboards.

        beat_schedule = {
            'cache-warmup-hourly': {
                'task': 'cache-warmup',
                'schedule': crontab(minute=1, hour='*'),  # @hourly
                'kwargs': {
                    'strategy_name': 'top_n_dashboards',
                    'top_n': 5,
                    'since': '7 days ago',
                },
            },
        }

    """

    name = "top_n_dashboards"

    def __init__(self, top_n: int = 5, since: str = "7 days ago") -> None:
        super().__init__()
        self.top_n = top_n
        self.since = parse_human_datetime(since) if since else None

    def get_tasks(self) -> list[CacheWarmupTask]:
        records = (
            db.session.query(Log.dashboard_id, func.count(Log.dashboard_id))
            .filter(and_(Log.dashboard_id.isnot(None), Log.dttm >= self.since))
            .group_by(Log.dashboard_id)
            .order_by(func.count(Log.dashboard_id).desc())
            .limit(self.top_n)
            .all()
        )
        dash_ids = [record.dashboard_id for record in records]
        dashboards = (
            db.session.query(Dashboard).filter(Dashboard.id.in_(dash_ids)).all()
        )

        return [
            get_task(chart, dashboard)
            for dashboard in dashboards
            for chart in dashboard.slices
        ]


class DashboardTagsStrategy(Strategy):  # pylint: disable=too-few-public-methods
    """
    Warm up charts in dashboards with custom tags.

        beat_schedule = {
            'cache-warmup-hourly': {
                'task': 'cache-warmup',
                'schedule': crontab(minute=1, hour='*'),  # @hourly
                'kwargs': {
                    'strategy_name': 'dashboard_tags',
                    'tags': ['core', 'warmup'],
                },
            },
        }
    """

    name = "dashboard_tags"

    def __init__(self, tags: Optional[list[str]] = None) -> None:
        super().__init__()
        self.tags = tags or []

    def get_tasks(self) -> list[CacheWarmupTask]:
        tasks = []
        tags = db.session.query(Tag).filter(Tag.name.in_(self.tags)).all()
        tag_ids = [tag.id for tag in tags]

        # add dashboards that are tagged
        tagged_objects = (
            db.session.query(TaggedObject)
            .filter(
                and_(
                    TaggedObject.object_type == "dashboard",
                    TaggedObject.tag_id.in_(tag_ids),
                )
            )
            .all()
        )
        dash_ids = [tagged_object.object_id for tagged_object in tagged_objects]
        tagged_dashboards = db.session.query(Dashboard).filter(
            Dashboard.id.in_(dash_ids)
        )
        for dashboard in tagged_dashboards:
            for chart in dashboard.slices:
                tasks.append(get_task(chart))

        # add charts that are tagged
        tagged_objects = (
            db.session.query(TaggedObject)
            .filter(
                and_(
                    TaggedObject.object_type == "chart",
                    TaggedObject.tag_id.in_(tag_ids),
                )
            )
            .all()
        )
        chart_ids = [tagged_object.object_id for tagged_object in tagged_objects]
        tagged_charts = db.session.query(Slice).filter(Slice.id.in_(chart_ids))
        for chart in tagged_charts:
            tasks.append(get_task(chart))

        return tasks


strategies = [DummyStrategy, TopNDashboardsStrategy, DashboardTagsStrategy]


@celery_app.task(name="fetch_url")
def fetch_url(data: str, headers: dict[str, str]) -> dict[str, str]:
    """
    Celery job to fetch url
    """
    result = {}
    try:
        url = get_url_path("ChartRestApi.warm_up_cache")

        if is_secure_url(url):
            logger.info("URL '%s' is secure. Adding Referer header.", url)
            headers.update({"Referer": url})

        # Fetch CSRF token for API request
        headers.update(fetch_csrf_token(headers))

        logger.info("Fetching %s with payload %s", url, data)
        req = request.Request(  # noqa: S310
            url, data=bytes(data, "utf-8"), headers=headers, method="PUT"
        )
        response = request.urlopen(  # pylint: disable=consider-using-with  # noqa: S310
            req, timeout=600
        )
        logger.info(
            "Fetched %s with payload %s, status code: %s", url, data, response.code
        )
        if response.code == 200:
            result = {"success": data, "response": response.read().decode("utf-8")}
        else:
            result = {"error": data, "status_code": response.code}
            logger.error(
                "Error fetching %s with payload %s, status code: %s",
                url,
                data,
                response.code,
            )
    except URLError as err:
        logger.exception("Error warming up cache!")
        result = {"error": data, "exception": str(err)}
    return result


@celery_app.task(name="cache-warmup")
def cache_warmup(
    strategy_name: str, *args: Any, **kwargs: Any
) -> Union[dict[str, list[str]], str]:
    """
    Warm up cache.

    This task periodically hits charts to warm up the cache.

    """
    logger.info("Loading strategy")
    class_ = None
    for class_ in strategies:
        if class_.name == strategy_name:  # type: ignore
            break
    else:
        message = f"No strategy {strategy_name} found!"
        logger.error(message, exc_info=True)
        return message

    logger.info("Loading %s", class_.__name__)
    try:
        strategy = class_(*args, **kwargs)
        logger.info("Success!")
    except TypeError:
        message = "Error loading strategy!"
        logger.exception(message)
        return message

    results: dict[str, list[str]] = {"scheduled": [], "errors": []}
    for task in strategy.get_tasks():
        username = task["username"]
        payload = json.dumps(task["payload"])
        if username:
            try:
                user = security_manager.get_user_by_username(username)
                cookies = MachineAuthProvider.get_auth_cookies(user)
                headers = {
                    "Cookie": f"session={cookies.get('session', '')}",
                    "Content-Type": "application/json",
                }
                logger.info("Scheduling %s", payload)
                fetch_url.delay(payload, headers)
                results["scheduled"].append(payload)
            except SchedulingError:
                logger.exception("Error scheduling fetch_url for payload: %s", payload)
                results["errors"].append(payload)
        else:
            logger.warn("Executor not found for %s", payload)

    return results


@celery_app.task(name="superset.tasks.cache.refresh_dashboard_cache")
def refresh_dashboard_cache() -> dict[str, Any]:
    """
    Refresh cache for specific dashboards based on CACHE_REFRESH_DASHBOARD_IDS environment variable.
    
    This task reads dashboard IDs from CACHE_REFRESH_DASHBOARD_IDS (comma-separated or JSON array)
    and refreshes all charts in those dashboards every 12 hours.
    """
    import os
    import json as json_lib
    from superset.commands.chart.warm_up_cache import ChartWarmUpCacheCommand
    
    logger.info("Starting dashboard cache refresh task")
    
    # Read dashboard IDs from environment variable
    dashboard_ids_env = os.getenv("CACHE_REFRESH_DASHBOARD_IDS", "")
    if not dashboard_ids_env:
        logger.info("CACHE_REFRESH_DASHBOARD_IDS not set, skipping cache refresh")
        return {"status": "skipped", "reason": "CACHE_REFRESH_DASHBOARD_IDS not set"}
    
    # Parse dashboard IDs (supports JSON array or comma-separated)
    # Supports formats:
    #   - JSON array: "[4,5,6]" or "[4 , 5, 6]" (with spaces)
    #   - Comma-separated: "4,5,6" or "4, 5, 6" (with spaces)
    try:
        dashboard_ids_env = dashboard_ids_env.strip()
        
        # Try JSON array first (if it starts with [)
        if dashboard_ids_env.startswith("["):
            # Parse JSON array (handles spaces: [4 , 5, 6])
            dashboard_ids = json_lib.loads(dashboard_ids_env)
            # Ensure it's a list of integers
            dashboard_ids = [int(id) for id in dashboard_ids]
        else:
            # Comma-separated list (handles spaces: "4, 5, 6" or "4,5,6")
            dashboard_ids = [
                int(id.strip()) 
                for id in dashboard_ids_env.split(",") 
                if id.strip()
            ]
    except (json_lib.JSONDecodeError, ValueError) as e:
        logger.error(f"Failed to parse CACHE_REFRESH_DASHBOARD_IDS: {e}")
        logger.error(f"Value received: {dashboard_ids_env}")
        return {"status": "error", "reason": f"Invalid CACHE_REFRESH_DASHBOARD_IDS format: {e}"}
    
    if not dashboard_ids:
        logger.info("No dashboard IDs found in CACHE_REFRESH_DASHBOARD_IDS")
        return {"status": "skipped", "reason": "No dashboard IDs found"}
    
    logger.info(f"Refreshing cache for dashboards: {dashboard_ids}")
    
    results = {
        "status": "success",
        "dashboards_processed": 0,
        "charts_refreshed": 0,
        "errors": []
    }
    
    try:
        # Get dashboards
        dashboards = db.session.query(Dashboard).filter(Dashboard.id.in_(dashboard_ids)).all()
        
        if not dashboards:
            logger.warning(f"No dashboards found with IDs: {dashboard_ids}")
            return {"status": "error", "reason": f"No dashboards found with IDs: {dashboard_ids}"}
        
        # Refresh charts in each dashboard
        for dashboard in dashboards:
            logger.info(f"Refreshing cache for dashboard: {dashboard.dashboard_title} (ID: {dashboard.id})")
            results["dashboards_processed"] += 1
            
            for chart in dashboard.slices:
                try:
                    # Use ChartWarmUpCacheCommand to refresh chart cache
                    # This will force refresh the chart data and cache it
                    result = ChartWarmUpCacheCommand(
                        chart_or_id=chart.id,
                        dashboard_id=dashboard.id,
                        extra_filters=None
                    ).run()
                    
                    if result.get("viz_error"):
                        logger.warning(
                            f"Error refreshing chart {chart.id} in dashboard {dashboard.id}: {result.get('viz_error')}"
                        )
                        results["errors"].append({
                            "chart_id": chart.id,
                            "dashboard_id": dashboard.id,
                            "error": result.get("viz_error")
                        })
                    else:
                        logger.info(f"Successfully refreshed chart {chart.id} in dashboard {dashboard.id}")
                        results["charts_refreshed"] += 1
                        
                except Exception as e:
                    logger.error(f"Failed to refresh chart {chart.id} in dashboard {dashboard.id}: {e}", exc_info=True)
                    results["errors"].append({
                        "chart_id": chart.id,
                        "dashboard_id": dashboard.id,
                        "error": str(e)
                    })
        
        logger.info(
            f"Cache refresh completed: {results['dashboards_processed']} dashboards, "
            f"{results['charts_refreshed']} charts refreshed, {len(results['errors'])} errors"
        )
        
        return results
        
    except Exception as e:
        logger.error(f"Failed to refresh dashboard cache: {e}", exc_info=True)
        return {"status": "error", "reason": str(e)}
