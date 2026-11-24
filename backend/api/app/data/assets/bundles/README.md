# Published bundle manifests

One JSON file per published bundle, at `<assembly accession>/<bundle_id>.json`, written only
by `scripts/publish_assets.py`. The API serves every manifest here, so only bundles published
on a server the deployment's users can reach belong in this directory. The SARS-CoV-2 pilot bundle
made against a local Galaxy lives in `tests/data/assets/bundles/` instead.
