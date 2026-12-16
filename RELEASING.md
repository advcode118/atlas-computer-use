# Releasing Compass

## Prerequisites

Before your first release:

1. Go to **Settings > Environments** in the GitHub repository and create an environment named `pypi`.
2. The PyPI trusted publisher is already configured for:
   - Project: `compass-browser`
   - Owner: `advcode118`
   - Repository: `atlas-computer-use`
   - Workflow: `publish-pypi.yml`
   - Environment: `pypi`

## Publishing a release

1. **Bump the version** in `pyproject.toml`:

   ```toml
   version = "1.0.2"  # or whatever the new version is
   ```

2. **Commit and push** the version bump:

   ```bash
   git add pyproject.toml
   git commit -m "Bump to 1.0.2"
   git push
   ```

3. **Create a GitHub release**:
   - Go to <https://github.com/advcode118/atlas-computer-use/releases/new>
   - Tag: `v1.0.2` (must match the version in pyproject.toml with a `v` prefix)
   - Title: `v1.0.2`
   - Description: release notes
   - Click **Publish release**

4. The workflow builds, tests, publishes to PyPI and attaches the wheel to the release automatically.

## Verification

After the workflow completes:

```bash
pip install compass-browser
compass --help
compass-mcp --help
```
