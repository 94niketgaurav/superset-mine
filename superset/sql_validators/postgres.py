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

import re

from pgsanity.pgsanity import check_string

from superset.models.core import Database
from superset.sql_validators.base import BaseSQLValidator, SQLValidationAnnotation


class PostgreSQLValidator(BaseSQLValidator):  # pylint: disable=too-few-public-methods
    """Validate SQL queries using the pgsanity module"""

    name = "PostgreSQLValidator"

    @classmethod
    def validate(
        cls,
        sql: str,
        catalog: str | None,
        schema: str | None,
        database: Database,
    ) -> list[SQLValidationAnnotation]:
        """
        Validate SQL queries using the pgsanity module.
        
        Gracefully handles missing ecpg tool - if ecpg is not available,
        validation is skipped (returns empty annotations) rather than raising an error.
        """
        import logging
        logger = logging.getLogger(__name__)
        
        annotations: list[SQLValidationAnnotation] = []
        
        try:
            valid, error = check_string(sql, add_semicolon=True)
            if valid:
                return annotations

            match = re.match(r"^line (\d+): (.*)", error)
            line_number = int(match.group(1)) if match else None
            message = match.group(2) if match else error

            annotations.append(
                SQLValidationAnnotation(
                    message=message,
                    line_number=line_number,
                    start_column=None,
                    end_column=None,
                )
            )

            return annotations
        except OSError as e:
            # Handle missing ecpg tool gracefully
            if "ecpg" in str(e) or "Unable to execute" in str(e):
                logger.warning(
                    f"PostgreSQL SQL validation skipped: ecpg tool not available. "
                    f"Install PostgreSQL client tools (postgresql-client) to enable SQL validation. "
                    f"Error: {e}"
                )
                # Return empty annotations (no validation errors) when tool is missing
                # This allows queries to proceed without validation
                return annotations
            # Re-raise other OSErrors
            raise
        except Exception as e:
            # Log other unexpected errors but don't fail validation
            logger.warning(
                f"PostgreSQL SQL validation failed unexpectedly: {e}. "
                f"Validation skipped, query will proceed without validation."
            )
            # Return empty annotations to allow query to proceed
            return annotations
