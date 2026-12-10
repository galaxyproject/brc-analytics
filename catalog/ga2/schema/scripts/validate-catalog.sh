#!/bin/bash

source ./catalog/ga2/schema/scripts/source-file-schema-names.sh

uv run python -m catalog.py_package.catalog_build.schema_utils.validate_catalog "./catalog/ga2/source" "${SOURCE_FILE_SCHEMA_NAMES[@]}"
