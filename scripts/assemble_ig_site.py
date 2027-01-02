#!/usr/bin/env python3
"""Assemble the GitHub Pages site of a FHIR implementation guide from its releases.

The GitHub releases are the only source of truth, nothing is kept between runs.
The site contains:

- the latest version at the root and the newest versions in a directory each: /1.2.3/
  Of older versions, only the package is included: /1.0.0/package.tgz
- optionally, the development build: /dev/
- history.html, which the IG Publisher links to from every page
- package-list.json, which the IG Publisher reads to compare an IG with its previous
  version
- package-feed.xml, the RSS feed that the FHIR package registries read. It links to the
  packages attached to the releases.

The banner on every page is updated to tell whether there is a newer version.

Requires the GitHub CLI.
"""

import argparse
import html
import json
import re
import shutil
import subprocess  # nosec B404
import sys
import tarfile
import tempfile
import time
import zipfile
from datetime import UTC, datetime
from email.utils import format_datetime
from pathlib import Path
from xml.etree import ElementTree as ET  # nosec B405 - only used for writing

ATOM = "http://www.w3.org/2005/Atom"
DC = "http://purl.org/dc/elements/1.1/"
FHIR = "http://hl7.org/fhir/feed"

MAX_SITE_BYTES = 1_000_000_000

# the publisher's own end marker of published versions is followed by a superfluous >
BANNER = re.compile(
    r'(<!-- ?ReleaseHeader ?--><p id="publish-box[^"]*">).*?'
    r"<!-- ?EndReleaseHeader ?-->>?",
    re.DOTALL,
)


def gh(*args):
    """Run the GitHub CLI and return its output."""
    return subprocess.run(  # nosec B603 B607
        ["gh", *args], check=True, stdout=subprocess.PIPE, text=True
    ).stdout


def get_releases(repository, tag):
    """Return all published releases, waiting for the one with the given tag, if any."""
    for _ in range(6):
        pages = gh(
            "api",
            "--paginate",
            "--slurp",
            f"repos/{repository}/releases?per_page=100",
        )
        releases = [r for page in json.loads(pages) for r in page if not r["draft"]]
        if not tag or any(r["tag_name"] == tag for r in releases):
            return releases
        time.sleep(5)
    sys.exit(f"::error::There is no published release for the tag {tag}")


def download(repository, tag, asset, directory):
    """Download a release asset and return its path."""
    gh(
        "release",
        "download",
        tag,
        "--repo",
        repository,
        "--pattern",
        asset,
        "--dir",
        str(directory),
        "--clobber",
    )
    return directory / asset


def read_package_json(path):
    """Return the package.json of a FHIR package, or None for other archives."""
    try:
        with tarfile.open(path) as tar:
            file = tar.extractfile("package/package.json")
            if file is None:  # not a regular file
                return None
            package = json.load(file)
    except (KeyError, tarfile.TarError, ValueError):
        return None
    return package if package.get("fhirVersions") else None


def get_packages(repository, releases, directory):
    """Return the FHIR packages attached to the releases, the newest release first."""
    packages = []
    for release in releases:
        assets = {a["name"]: a["browser_download_url"] for a in release["assets"]}
        for name, url in assets.items():
            if not name.endswith(".tgz"):
                continue
            archive = download(repository, release["tag_name"], name, directory)
            package = read_package_json(archive)
            if package is None or package.get("notForPublication"):
                print(f"Skipping {name} of {release['tag_name']}: not a published IG")
                continue
            site = f"{name.removesuffix('.tgz')}-site.zip"
            packages.append(
                {
                    "json": package,
                    "archive": archive,
                    "version": package["version"],
                    "tag": release["tag_name"],
                    "url": url,
                    "release_url": release["html_url"],
                    "site": site if site in assets else None,
                    "published": datetime.fromisoformat(release["published_at"]),
                }
            )
    return sorted(packages, key=lambda p: p["published"], reverse=True)


def semver_key(version):
    """Return a sort key that implements the precedence rules of semantic versioning."""
    core, _, prerelease = version.partition("-")
    return (
        [int(part) for part in re.findall(r"\d+", core)],
        not prerelease,
        [
            (0, int(part), "") if part.isdigit() else (1, 0, part)
            for part in prerelease.split(".")
        ],
    )


def get_title(package):
    """Return the package's human-readable title."""
    return package.get("title") or package["name"]


def get_description(package):
    """Return the package's description without the IG Publisher's build date."""
    description = package.get("description") or get_title(package)
    return re.sub(r"\s*\(built [^()]*\)$", "", description)


def get_creator(package, default):
    """Return the name of the package's author."""
    author = package.get("author") or next(iter(package.get("maintainers", [])), None)
    if isinstance(author, dict):
        author = author.get("name")
    return author or default


def write_feed(packages, site_url, owner, path):
    """Write the RSS feed, in the format of https://hl7.org/fhir/package-feed.xml."""
    for prefix, uri in (("atom", ATOM), ("dc", DC), ("fhir", FHIR)):
        ET.register_namespace(prefix, uri)

    def add(parent, tag, text, **attributes):
        ET.SubElement(parent, tag, attributes).text = text

    feed_url = f"{site_url}/package-feed.xml"
    title = get_title(packages[0]["json"])

    rss = ET.Element("rss", version="2.0")
    channel = ET.SubElement(rss, "channel")
    add(channel, "title", f"{title} - FHIR packages")
    add(channel, "description", f"FHIR packages of {title}")
    add(channel, "link", site_url)
    add(channel, "generator", "https://github.com/miracum/ig-build-tools")
    add(channel, "lastBuildDate", format_datetime(datetime.now(UTC)))
    add(
        channel,
        f"{{{ATOM}}}link",
        None,
        href=feed_url,
        rel="self",
        type="application/rss+xml",
    )
    add(channel, "pubDate", format_datetime(packages[0]["published"]))
    add(channel, "language", "en")
    add(channel, "ttl", "600")

    for package in packages:
        package_json = package["json"]
        item = ET.SubElement(channel, "item")
        add(item, "title", f"{package_json['name']}#{package['version']}")
        add(item, "description", get_description(package_json))
        add(item, "link", package["url"])
        # the registries require the attribute
        add(item, "guid", package["url"], isPermaLink="true")
        add(item, f"{{{DC}}}creator", get_creator(package_json, owner))
        add(item, f"{{{FHIR}}}version", package_json["fhirVersions"][0])
        add(item, f"{{{FHIR}}}kind", "IG")
        add(item, "pubDate", format_datetime(package["published"]))

    ET.indent(rss)
    ET.ElementTree(rss).write(path, encoding="UTF-8", xml_declaration=True)


def write_history(packages, hosted, has_dev_build, path):
    """Write a page that lists all published versions."""
    title = html.escape(get_title(packages[0]["json"]))
    dev_link = (
        ' | <a href="dev/index.html">Development build</a>' if has_dev_build else ""
    )
    rows = []
    for package in packages:
        version = html.escape(package["version"])
        if package["version"] in hosted:
            version = f'<a href="{version}/index.html">{version}</a>'
        rows.append(
            f"<tr><td>{version}</td><td>{package['published']:%Y-%m-%d}</td>"
            f'<td><a href="{html.escape(package["url"])}">Package</a></td>'
            f'<td><a href="{html.escape(package["release_url"])}">Release notes</a>'
            "</td></tr>"
        )
    path.write_text(
        f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} - Version history</title>
<style>
body {{
  font-family: sans-serif;
  margin: 2rem auto;
  max-width: 50rem;
  padding: 0 1rem;
}}
td {{ padding: 0.25rem 1.5rem 0.25rem 0; }}
</style>
</head>
<body>
<h1>{title}</h1>
<p>
<a href="index.html">Latest version</a> |
<a href="package-feed.xml">Package feed</a>{dev_link}
</p>
<table>
{chr(10).join(rows)}
</table>
</body>
</html>
""",
        encoding="utf-8",
    )


def write_package_list(by_version, latest, site_url, has_dev_build, path):
    """Write the package-list.json, with the newest version first.

    The IG Publisher expects this order.
    """
    package_json = latest["json"]
    versions = []
    if has_dev_build:
        versions.append(
            {
                "version": "current",
                "desc": "Development build (latest in version control)",
                "path": f"{site_url}/dev",
                "status": "ci-build",
                "current": True,
            }
        )
    for package in by_version:
        _, _, prerelease = package["version"].partition("-")
        if "ballot" in prerelease:
            status = "ballot"
        else:
            status = "preview" if prerelease else "release"
        entry = {
            "version": package["version"],
            "date": f"{package['published']:%Y-%m-%d}",
            "desc": f"Release {package['version']}",
            "path": f"{site_url}/{package['version']}",
            "status": status,
            "sequence": f"Version {package['version'].split('.')[0]}",
            "fhirversion": package["json"]["fhirVersions"][0],
        }
        if package is latest:
            entry["current"] = True
        versions.append(entry)

    package_list = {
        "package-id": package_json["name"],
        "title": get_title(package_json),
        "canonical": package_json["canonical"],
        "introduction": get_description(package_json),
        "list": versions,
    }
    path.write_text(json.dumps(package_list, indent=2) + "\n", encoding="utf-8")


def extract_site(archive, directory):
    """Extract the rendered IG, which is in site/, from a full-ig.zip."""
    with tempfile.TemporaryDirectory() as temp, zipfile.ZipFile(archive) as zip_file:
        # zipfile, unlike tarfile, never extracts to outside of the directory
        zip_file.extractall(temp)  # nosec B202
        shutil.copytree(Path(temp, "site"), directory, dirs_exist_ok=True)
    # the IG's download page links to it
    shutil.copy(archive, directory / "full-ig.zip")


def list_pages(directory):
    """Return the paths of all HTML pages, relative to the directory."""
    return [p.relative_to(directory) for p in directory.rglob("*.html")]


def write_banners(directory, pages, statement, latest, root_pages, site_url):
    """Replace the banner that the IG Publisher adds to every page.

    If there is a latest version to refer to, its link leads to the same page if it
    exists there.
    """
    for page in pages:
        path = directory / page
        content = path.read_bytes().decode("utf-8", errors="surrogateescape")
        banner = statement
        if latest:
            target = f"/{page.as_posix()}" if page in root_pages else "/index.html"
            banner += (
                f' <a data-no-external="true" href="{html.escape(site_url + target)}">'
                f"{html.escape(latest['version'])}</a>."
            )
        if root_pages:
            banner += (
                " For a full list of available versions, see the "
                '<a data-no-external="true" '
                f'href="{html.escape(site_url)}/history.html">'
                "Directory of published versions</a>."
            )
        updated = BANNER.sub(
            lambda match, banner=banner: (
                f"{match[1]}{banner}</p><!--EndReleaseHeader-->"
            ),
            content,
        )
        if updated != content:
            path.write_bytes(updated.encode("utf-8", errors="surrogateescape"))


def add_versions(by_version, latest, hosted, get_site, site_url, output):
    """Add the latest version to the root, and all versions to their own directories."""
    extract_site(get_site(latest), output)
    root_pages = set(list_pages(output))
    for package in by_version:
        directory = output / package["version"]
        if package not in hosted:
            # package-list.json refers to it
            directory.mkdir(exist_ok=True)
            shutil.copy(package["archive"], directory / "package.tgz")
            write_redirect("../history.html", directory / "index.html")
            continue

        print(f"Adding {package['version']}")
        extract_site(get_site(package), directory)
        statement = (
            f"This page is part of the {html.escape(get_title(package['json']))} "
            f"(v{html.escape(package['version'])}). "
        )
        if package is latest:
            statement += "This is the current published version."
            refer_to = None
            write_banners(output, root_pages, statement, None, root_pages, site_url)
        else:
            refer_to = latest
            if semver_key(package["version"]) > semver_key(latest["version"]):
                statement += "This version is a pre-release. The current version is"
            else:
                statement += "The current version which supersedes this version is"
        write_banners(
            directory,
            list_pages(directory),
            statement,
            refer_to,
            root_pages,
            site_url,
        )
    return root_pages


def add_dev_build(dev_build, commit, latest, root_pages, site_url, output):
    """Add the development build, given the directory with its package and site."""
    package = read_package_json(next(dev_build.glob("*.tgz")))
    directory = output / "dev"
    print("Adding the development build")
    extract_site(next(dev_build.glob("*-site.zip")), directory)
    statement = (
        "This page is part of the development build of the "
        f"{html.escape(get_title(package))} from {datetime.now(UTC):%Y-%m-%d} "
        f"(commit {html.escape(commit[:7])}). "
    )
    if latest:
        statement += "The current published version is"
    else:
        statement += "No version has been published yet."
    write_banners(
        directory, list_pages(directory), statement, latest, root_pages, site_url
    )


def write_redirect(target, path):
    """Write a page that redirects to another one."""
    path.write_text(
        f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Redirect</title>
<meta http-equiv="refresh" content="0; url={target}">
</head>
<body><a href="{target}">{target}</a></body>
</html>
""",
        encoding="utf-8",
    )


def main():
    """Assemble the site."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", required=True, help="owner/name")
    parser.add_argument("--tag", default="", help="tag that has to be included")
    parser.add_argument("--site-url", required=True)
    parser.add_argument("--site-versions", type=float, default=10)
    parser.add_argument(
        "--dev-build", type=Path, help="directory with the package and site"
    )
    parser.add_argument("--dev-commit", default="", help="commit of the dev build")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory() as temp:
        temp = Path(temp)
        releases = get_releases(args.repository, args.tag)
        packages = get_packages(args.repository, releases, temp)
        if args.tag and not any(p["tag"] == args.tag and p["site"] for p in packages):
            sys.exit(
                f"::error::The release {args.tag} doesn't contain the package and site"
            )

        by_version = sorted(
            packages, key=lambda p: semver_key(p["version"]), reverse=True
        )
        latest, root_pages = None, set()
        hosted = [p for p in by_version if p["site"]]
        if hosted:
            # the root is the latest stable version, if there is one
            latest = next((p for p in hosted if "-" not in p["version"]), hosted[0])
            hosted = hosted[: max(1, int(args.site_versions))]
            if latest not in hosted:
                hosted[-1] = latest

            root_pages = add_versions(
                by_version,
                latest,
                hosted,
                lambda p: download(args.repository, p["tag"], p["site"], temp),
                args.site_url,
                args.output,
            )
            write_history(
                packages,
                {p["version"] for p in hosted},
                args.dev_build is not None,
                args.output / "history.html",
            )
            write_package_list(
                by_version,
                latest,
                args.site_url,
                args.dev_build is not None,
                args.output / "package-list.json",
            )
            write_feed(
                packages,
                args.site_url,
                args.repository.split("/")[0],
                args.output / "package-feed.xml",
            )
        else:
            print("There are no releases yet")
            write_redirect("dev/index.html", args.output / "index.html")

    if args.dev_build:
        add_dev_build(
            args.dev_build,
            args.dev_commit,
            latest,
            root_pages,
            args.site_url,
            args.output,
        )

    size = sum(f.stat().st_size for f in args.output.rglob("*") if f.is_file())
    print(f"{len(packages)} published packages, {size / 1e6:.0f} MB in total")
    if size > MAX_SITE_BYTES:
        print(
            "::warning::The site exceeds the 1 GB limit of GitHub Pages. "
            "Lower site-versions to host fewer versions."
        )


if __name__ == "__main__":
    main()
