# Upgrade Reference: Company Custom Files

## What is this file?
This lists all 108 files that YOUR COMPANY customized on top of Apache Superset 5.0.
These are the files from the PR: prod_release_jeeves → 5.0

When resolving merge conflicts during the 6.0 upgrade:
- If a conflicting file IS in this list → merge carefully (keep our changes)
- If a conflicting file is NOT in this list → accept 6.0 version as-is

---

## NEW FILES (created by your company, don't exist in Apache Superset)
These have ZERO conflict risk - just keep them.

- custom_superset_config.py
- wsgi_with_prefix.py
- init-and-run.sh
- init-and-run-combined.sh
- init-and-run-flask-only.sh
- init-and-run-worker-websocket.sh
- run_local_insights.sh
- Dockerfile.production
- Dockerfile.celery-worker
- Dockerfile.combined
- Dockerfile.flask-only
- Dockerfile.websocket
- Dockerfile.worker-websocket
- build-production.sh
- build-combined-image.sh
- build-split-images.sh
- k8s-deployment.yml
- k8s-celery-worker-deployment.yaml
- k8s-combined-deployment-updated.yaml
- k8s-flask-only-deployment.yaml
- k8s-worker-websocket-deployment.yaml
- CHANGES_FOR_PRODUCTION.md
- PRODUCTION_DEPLOYMENT.md
- check-celery-user-id.sh
- check-redis-config.sh
- diagnose-services.sh
- fix-npm-deps.sh
- superset-websocket/extend-jwt-secret.sh
- superset/tasks/cache.py
- superset-frontend/src/views/index.tsx
- superset-frontend/packages/superset-ui-core/src/utils/constants.ts

## DELETED FILES (your company removed these from Apache's repo)
- CHANGELOG.md (deleted)
- CODE_OF_CONDUCT.md (deleted)
- CONTRIBUTING.md (deleted)
- docker-compose.yml (deleted)
- docker-compose-non-dev.yml (deleted)
- docker-compose-image-tag.yml (deleted)

## MODIFIED BACKEND FILES (need careful merge with 6.0)
- superset/security/manager.py
- superset/initialization/__init__.py
- superset/async_events/api.py
- superset/async_events/async_query_manager.py
- superset/async_events/cache_backend.py
- superset/charts/api.py
- superset/charts/data/api.py
- superset/dashboards/api.py
- superset/commands/sql_lab/results.py
- superset/common/utils/query_cache_manager.py
- superset/connectors/sqla/models.py
- superset/db_engine_specs/mysql.py
- superset/embedded/view.py
- superset/models/core.py
- superset/models/dashboard.py
- superset/models/helpers.py
- superset/models/slice.py
- superset/models/sql_lab.py
- superset/sql_validators/postgres.py
- superset/sqllab/api.py
- superset/tasks/async_queries.py
- superset/tasks/celery_app.py
- superset/tasks/thumbnails.py
- superset/templates/superset/basic.html
- superset/utils/log.py
- superset/utils/pdf.py
- superset/utils/screenshots.py
- superset/utils/webdriver.py
- superset/views/core.py
- superset/views/dashboard/views.py
- superset/views/datasource/views.py
- superset/views/health.py

## MODIFIED FRONTEND FILES (need careful merge with 6.0)
- superset-frontend/package.json
- superset-frontend/package-lock.json
- superset-frontend/webpack.config.js
- superset-frontend/webpack.proxy-config.js
- superset-frontend/packages/superset-ui-core/src/connection/SupersetClientClass.ts
- superset-frontend/packages/superset-ui-core/src/connection/callApi/callApi.ts
- superset-frontend/packages/superset-ui-core/src/components/index.ts
- superset-frontend/packages/superset-ui-core/src/index.ts
- superset-frontend/packages/superset-ui-core/src/utils/index.ts
- superset-frontend/src/SqlLab/components/ResultSet/index.tsx
- superset-frontend/src/components/Chart/chartAction.js
- superset-frontend/src/components/GridTable/index.tsx
- superset-frontend/src/components/Tooltip/index.tsx
- superset-frontend/src/dashboard/actions/dashboardState.js
- superset-frontend/src/dashboard/components/AddSliceCard/AddSliceCard.tsx
- superset-frontend/src/dashboard/components/nativeFilters/FilterBar/index.tsx
- superset-frontend/src/embedded/index.tsx
- superset-frontend/src/explore/components/ExploreChartPanel/index.jsx
- superset-frontend/src/explore/components/ExploreViewContainer/index.jsx
- superset-frontend/src/explore/components/controls/TextAreaControl.jsx
- superset-frontend/src/explore/exploreUtils/index.js
- superset-frontend/src/features/charts/ChartCard.tsx
- superset-frontend/src/features/dashboards/DashboardCard.tsx
- superset-frontend/src/features/home/SavedQueries.tsx
- superset-frontend/src/features/tags/TagCard.tsx
- superset-frontend/src/middleware/asyncEvent.ts
- superset-frontend/src/middleware/loggerMiddleware.js
- superset-frontend/src/preamble.ts
- superset-frontend/src/setup/setupClient.ts
- superset-frontend/src/utils/hostNamesConfig.js
- superset-frontend/src/views/App.tsx

## MODIFIED CONFIG/DEPENDENCY FILES
- pyproject.toml
- requirements/base.in
- requirements/base.txt
- docker/pythonpath_dev/superset_config.py

## OTHER
- superset-websocket/src/index.ts
- superset-websocket/tsconfig.json
- superset/static/appbuilder (symlink)
- .cursor/commands/insights.md
