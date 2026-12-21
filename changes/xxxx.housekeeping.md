Updated Renovate configuration to additionally manage GitHub Actions dependencies.
Updated Renovate configuration to propose minor-version updates to Python and NPM dependencies in `develop` rather than `next`.
Updated Renovate configuration to manage Python and GitHub Actions dependencies in `ltm-2.4` as well.
Updated `prepare_release` GitHub Action to also refresh NPM dependencies and rebuild the UI `dist` files.
Updated Renovate configuration to not open pull requests for lock-file refreshes, as that's now handled in the release process.
