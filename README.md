# ig-build-tools

![License](https://img.shields.io/github/license/miracum/ig-build-tools)
[![OpenSSF Scorecard](https://api.securityscorecards.dev/projects/github.com/miracum/ig-build-tools/badge)](https://api.securityscorecards.dev/projects/github.com/miracum/ig-build-tools)
[![SLSA 3](https://slsa.dev/images/gh-badge-level3.svg)](https://slsa.dev)

A container image including useful tools for building FHIR implementation guides.

## Run

Mount a local file system containing a FHIR Shorthand project to
the default workspace path at `/opt/ig-build-tools/workspace`:

```sh
docker run --rm -it -v $PWD/example/:/opt/ig-build-tools/workspace ghcr.io/miracum/ig-build-tools:latest
```

Then within the container:

```sh
$ sushi .
# ...
$ java -jar /usr/local/bin/publisher.jar -ig ig.ini
# ...
```

## Publish an IG with GitHub Actions

The reusable workflow [publish-ig.yaml](.github/workflows/publish-ig.yaml) builds an IG within
this image and publishes it:

1. The FHIR package and the rendered IG are attached to the GitHub release, together with an
   [in-toto build provenance attestation](https://docs.github.com/en/actions/concepts/security/artifact-attestations)
   and keyless [Cosign](https://docs.sigstore.dev/) signatures. Draft releases are then published.
2. The GitHub Pages site is assembled from all releases. It contains:
   - the latest version at the root, and the newest ones at `/<version>/`. The banner on each page
     tells whether there is a newer version.
   - the current state of the default branch at `/dev/`, updated on every push
   - the `package-feed.xml` for the FHIR package registry
   - a `history.html` and the `package-list.json`. The IG Publisher uses the latter to compare an IG
     with its previous version, if the IG's canonical URL leads to the site and the previous
     version is available from the FHIR package registry.

Before anything is published, the package and the rendered IG are scanned for leaked secrets using
[Kingfisher](https://github.com/mongodb/kingfisher). This is also done for pull requests.

Downloaded FHIR packages and terminology server responses are cached between builds. Releases are always
built from scratch.

There can be one IG per repository.

### Repository setup

Enable GitHub Pages with GitHub Actions as its source in the repository's settings, or using the GitHub CLI:

```sh
gh api -X POST repos/OWNER/REPO/pages -f build_type=workflow
```

Optionally, but recommended, enable [immutable releases](https://docs.github.com/en/code-security/concepts/supply-chain-security/immutable-releases),
so that published packages can never change:

```sh
gh api -X PUT repos/OWNER/REPO/immutable-releases
```

As nothing can be added to an immutable release once it's published, release-please or semantic-release
then have to create **draft** releases, as in the examples below. Drafts are also preferable without
immutable releases, as the release only becomes visible once it's complete.

The version of the IG is taken from the release's tag, overriding
the one in `sushi-config.yaml`. IGs that don't use SUSHI have to set the version themselves.

Use a template that the IG Publisher trusts, for example `fhir2.base.template`. Publishing fails for
IGs using the deprecated `fhir.base.template`.

### Using release-please

```yaml
name: ig

on:
  push:
    branches: [main]
  pull_request:
    branches: [main]

permissions: {}

jobs:
  release-please:
    if: github.event_name == 'push'
    runs-on: ubuntu-24.04
    permissions:
      contents: write
      issues: write
      pull-requests: write
    outputs:
      tag: ${{ steps.release.outputs.tag_name }}
    steps:
      - uses: googleapis/release-please-action@v5
        id: release

  ig:
    needs: release-please
    # also runs for pull requests, where the release-please job is skipped
    if: ${{ !cancelled() && !failure() }}
    uses: miracum/ig-build-tools/.github/workflows/publish-ig.yaml@master # better: pin to a release's commit
    permissions:
      contents: write
      pages: write
      id-token: write
      attestations: write
    with:
      # if there is no release, only the development build is published, and nothing for pull requests
      tag: ${{ needs.release-please.outputs.tag }}
```

`release-please-config.json`:

```json
{
  "packages": {
    ".": {
      "release-type": "simple",
      "draft": true,
      "force-tag-creation": true,
      "extra-files": [{ "type": "generic", "path": "sushi-config.yaml" }]
    }
  }
}
```

For drafts, `force-tag-creation` is required, as GitHub otherwise only creates the tag when the draft is published.
To keep the version in `sushi-config.yaml` up to date, annotate it: `version: 1.0.0 # x-release-please-version`.

### Using semantic-release

Replace the `release-please` job above with the following one, and the `ig` job's references to it:

```yaml
semantic-release:
  if: github.event_name == 'push'
  runs-on: ubuntu-24.04
  permissions:
    contents: write
    issues: write
    pull-requests: write
  outputs:
    tag: ${{ steps.release.outputs.new_release_git_tag }}
  steps:
    - uses: actions/checkout@v7
      with:
        fetch-depth: 0
    - uses: cycjimmy/semantic-release-action@v8
      id: release
      env:
        GITHUB_TOKEN: ${{ github.token }}
```

`.releaserc.json`:

```json
{
  "plugins": [
    "@semantic-release/commit-analyzer",
    "@semantic-release/release-notes-generator",
    ["@semantic-release/github", { "draftRelease": true }]
  ]
}
```

### Inputs

| Input               | Default                       | Description                                                                                                                            |
|---------------------|-------------------------------|----------------------------------------------------------------------------------------------------------------------------------------|
| `tag`               |                               | Tag of the release to publish. If empty, no version is published.                                                                      |
| `ig-directory`      | `.`                           | Directory containing the `ig.ini`.                                                                                                     |
| `site-url`          | `https://<owner>.github.io/…` | URL of the GitHub Pages site. Only needed for custom domains.                                                                          |
| `site-versions`     | `10`                          | How many of the newest versions to host in full. GitHub Pages sites are limited to 1 GB. The package feed always lists all versions.   |
| `dev-build`         | `true`                        | Publish the state of the default branch at `/dev/`. Right after a release, it's the same as the released version.                      |
| `fail-on-qa-errors` | `false`                       | Fail if the IG Publisher's QA report contains errors.                                                                                  |
| `scan-for-secrets`  | `true`                        | Scan the package and the rendered IG for leaked secrets, and fail if there are any.                                                    |
| `kingfisher-config` |                               | Path to a [Kingfisher configuration](https://github.com/mongodb/kingfisher/blob/main/docs/CONFIG.md), e.g. to exclude false positives. |
| `publisher-args`    |                               | Additional IG Publisher arguments, e.g. `-trust-template my.template`.                                                                 |

### Register the package feed

Once the first version is published, check the feed at `https://<owner>.github.io/<repository>/package-feed.xml`
using the [feed check](https://npm.fhir.org/packages/feed-check). Then, add it once to
[package-feeds.json](https://github.com/FHIR/ig-registry/blob/master/package-feeds.json) with a pull request.
The registry fetches all further versions by itself. It can only access public repositories.

### Verify a package

```sh
gh release download v1.0.0 --repo OWNER/REPO

# the release, including all its assets. Only for immutable releases
gh release verify v1.0.0 --repo OWNER/REPO

# the build provenance. Add --bundle my.package-1.0.0.intoto.jsonl to use the downloaded attestation
gh attestation verify my.package-1.0.0.tgz --repo OWNER/REPO \
  --signer-workflow miracum/ig-build-tools/.github/workflows/publish-ig.yaml

# the Cosign signature, which is issued to the reusable workflow
cosign verify-blob my.package-1.0.0.tgz \
  --bundle my.package-1.0.0.tgz.sigstore.json \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com \
  --certificate-identity-regexp '^https://github.com/miracum/ig-build-tools/.github/workflows/publish-ig.yaml@' \
  --certificate-github-workflow-repository OWNER/REPO
```

## Available tools

- [SUSHI](https://github.com/FHIR/sushi)
- [Firely.Terminal](https://fire.ly/products/firely-terminal/)
- [IG Publisher](https://github.com/HL7/fhir-ig-publisher)
- [Synthea](https://github.com/synthetichealth/synthea) (`java -jar /usr/local/bin/synthea.jar`)
- [Pathling CLI](https://pathling.csiro.au/docs/libraries/cli) (`pathling`)
- [blazectl](https://github.com/samply/blazectl)

### Pathling CLI

The Spark packages the Pathling CLI needs are already resolved into the Ivy cache at `/opt/ivy`,
so the CLI works without network access. It includes the S3A filesystem, so it can read and
write `s3a://` paths.

Besides root, the CLI runs as any user with an entry in `/etc/passwd`, for example the
`nonroot` user (`--user 65532:65532`). For users without one, Spark fails to start.

Both the Ivy cache and the S3A JARs are configured in `$SPARK_CONF_DIR/spark-defaults.conf`.
If you point `SPARK_CONF_DIR` to your own configuration, copy these settings to it. If you set
`spark.jars` yourself, include `/opt/spark/s3a-jars/*.jar` to keep the S3A filesystem.
