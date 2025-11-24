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

"""
This is the main entrypoint used by Celery workers. As such,
it needs to call create_app() in order to initialize things properly
"""

from typing import Any

from celery.signals import task_postrun, worker_process_init, task_received, task_prerun

# Superset framework imports
from superset import create_app
from superset.extensions import celery_app, db

# Init the Flask app / configure everything
flask_app = create_app()

# Need to import late, as the celery_app will have been setup by "create_app()"
# ruff: noqa: E402, F401
# pylint: disable=wrong-import-position, unused-import
from . import cache, scheduler, async_queries  # async_queries required for async chart/dashboard queries

# Explicitly import async query tasks to ensure they're registered
# This ensures load_chart_data_into_cache and load_explore_json_into_cache are available
# CRITICAL: These imports MUST happen after celery_app is created to ensure tasks are registered
from .async_queries import (  # noqa: F401
    load_chart_data_into_cache,
    load_explore_json_into_cache,
)

# Verify tasks are registered (for debugging)
import logging
logger = logging.getLogger(__name__)
try:
    registered_tasks = list(celery_app.tasks.keys())
    async_tasks = [
        task_name for task_name in registered_tasks 
        if 'load_chart_data_into_cache' in task_name or 'load_explore_json_into_cache' in task_name
    ]
    if async_tasks:
        logger.info(
            f"✅ Async query tasks registered on worker: {', '.join(async_tasks)}. "
            f"Total registered tasks: {len(registered_tasks)}"
        )
        # CRITICAL: Verify exact task names match what's being published
        expected_names = ['load_chart_data_into_cache', 'load_explore_json_into_cache']
        for expected_name in expected_names:
            if expected_name in registered_tasks:
                logger.info(f"✅ Task '{expected_name}' is registered (exact match)")
            else:
                # Check for partial matches
                partial_matches = [t for t in registered_tasks if expected_name in t]
                if partial_matches:
                    logger.warning(
                        f"⚠️  Task '{expected_name}' not found (exact match), but found partial matches: {partial_matches}"
                    )
                else:
                    logger.error(
                        f"❌ Task '{expected_name}' NOT REGISTERED! "
                        f"This will cause tasks to be published but not consumed by workers!"
                    )
    else:
        logger.error(
            "❌ Async query tasks not found in registered tasks! "
            "Tasks will be published but workers won't be able to execute them. "
            "Available tasks: " + ', '.join(list(registered_tasks)[:20]) + "..."
        )
except Exception as e:
    logger.error(f"❌ Could not verify async query task registration: {e}", exc_info=True)

# Export the celery app globally for Celery (as run on the cmd line) to find
app = celery_app


@worker_process_init.connect
def reset_db_connection_pool(**kwargs: Any) -> None:  # pylint: disable=unused-argument
    with flask_app.app_context():
        # https://docs.sqlalchemy.org/en/14/core/connections.html#engine-disposal
        db.engine.dispose()


@task_received.connect
def task_received_handler(sender=None, request=None, **kwargs):  # pylint: disable=unused-argument
    """
    Log when a task is received by a Celery worker.
    This helps debug if tasks are reaching workers but not being processed.
    """
    if request and hasattr(request, 'task_name'):
        task_name = request.task_name
        task_id = request.id if hasattr(request, 'id') else 'unknown'
        # Extract worker info to verify distribution
        worker_name = 'unknown'
        try:
            if hasattr(request, 'hostname'):
                worker_name = request.hostname.split('@')[1] if '@' in request.hostname else request.hostname
        except Exception:
            pass
        
        # Only log async query tasks to reduce noise
        if 'load_chart_data_into_cache' in task_name or 'load_explore_json_into_cache' in task_name:
            # Extract job_id from args if available
            job_id = 'unknown'
            try:
                if hasattr(request, 'args') and request.args and len(request.args) > 0:
                    job_metadata = request.args[0] if isinstance(request.args[0], dict) else {}
                    job_id = job_metadata.get('job_id', 'unknown')
            except Exception:
                pass
            logger.info(
                f"📥 Celery worker received task: task_name={task_name}, "
                f"task_id={task_id}, job_id={job_id}, worker={worker_name}"
            )


@task_prerun.connect
def task_prerun_handler(sender=None, task_id=None, task=None, args=None, kwargs=None, **kwds):  # pylint: disable=unused-argument
    """
    Log when a task is about to start executing.
    This helps debug if tasks are received but not starting.
    """
    if task and hasattr(task, 'name'):
        task_name = task.name
        # Extract worker info to verify distribution
        worker_name = 'unknown'
        try:
            if sender and hasattr(sender, 'hostname'):
                worker_name = sender.hostname.split('@')[1] if '@' in sender.hostname else sender.hostname
        except Exception:
            pass
        
        # Only log async query tasks to reduce noise
        if 'load_chart_data_into_cache' in task_name or 'load_explore_json_into_cache' in task_name:
            # Extract job_id from args if available
            job_id = 'unknown'
            try:
                if args and len(args) > 0:
                    job_metadata = args[0] if isinstance(args[0], dict) else {}
                    job_id = job_metadata.get('job_id', 'unknown')
            except Exception:
                pass
            logger.info(
                f"▶️  Celery worker starting task execution: task_name={task_name}, "
                f"task_id={task_id}, job_id={job_id}, worker={worker_name}"
            )


@task_postrun.connect
def teardown(  # pylint: disable=unused-argument
    retval: Any,
    *args: Any,
    **kwargs: Any,
) -> None:
    """
    After each Celery task teardown the Flask-SQLAlchemy session.

    Note for non eagar requests Flask-SQLAlchemy will perform the teardown.

    :param retval: The return value of the task
    :see: https://docs.celeryq.dev/en/stable/userguide/signals.html#task-postrun
    :see: https://gist.github.com/twolfson/a1b329e9353f9b575131
    """

    if flask_app.config.get("SQLALCHEMY_COMMIT_ON_TEARDOWN"):
        if not isinstance(retval, Exception):
            db.session.commit()  # pylint: disable=consider-using-transaction

    if not flask_app.config.get("CELERY_ALWAYS_EAGER"):
        db.session.remove()
