#!/usr/bin/env python3
"""Run and reap single-service, stateless venture previews from the Docker host."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import time
import uuid

OWNER = "io.nix.factory.preview"
TEMPLATE = Path(__file__).with_name("compose.preview.yaml")
COMMIT = r"[0-9a-f]{40}"
RUN_ID = r"[0-9a-f]{12}"
IMAGE_REF = r"[a-z0-9][a-z0-9./:_-]*:[\w][\w.-]{0,127}@sha256:[0-9a-f]{64}"


def project_name(pr, ref, run):
    if type(pr) is not int or not 1 <= pr <= 9_999_999_999:
        raise ValueError("PR number must be a positive integer of at most ten digits")
    if (not isinstance(ref, str) or not re.fullmatch(COMMIT, ref)
            or not isinstance(run, str) or not re.fullmatch(RUN_ID, run)):
        raise ValueError("Use a full lowercase commit SHA and a 12-character preview run ID")
    return f"verify-pr-{pr}-{ref[:12]}-{run}"


def preview_env(pr, ref, image, ttl_minutes, now, run):
    project = project_name(pr, ref, run)
    if not re.fullmatch(IMAGE_REF, image, flags=re.ASCII):
        raise ValueError("Use a venture image with an exact tag and sha256 digest")
    if type(ttl_minutes) is not int or not 1 <= ttl_minutes <= 1440:
        raise ValueError("Preview TTL must be between 1 and 1440 minutes")
    return {
        "PREVIEW_PROJECT": project,
        "PREVIEW_PR": str(pr),
        "PREVIEW_REF": ref,
        "PREVIEW_RUN": run,
        "PREVIEW_IMAGE": image,
        "PREVIEW_EXPIRES_AT": str(now + ttl_minutes * 60),
    }


def is_expired_preview(container_id, labels, now):
    if not re.fullmatch(r"[0-9a-f]{64}", container_id) or not isinstance(labels, dict):
        return False
    if (labels.get(OWNER) != "v1" or labels.get("com.docker.compose.service") != "app"
            or labels.get("com.docker.compose.oneoff") != "False"):
        return False
    pr = labels.get(f"{OWNER}.pr", "")
    expires = labels.get(f"{OWNER}.expires-at", "")
    if not isinstance(pr, str) or not re.fullmatch(r"[1-9][0-9]{0,9}", pr):
        return False
    if not isinstance(expires, str) or not re.fullmatch(r"[1-9][0-9]{9}", expires):
        return False
    try:
        project = project_name(int(pr), labels.get(f"{OWNER}.ref", ""), labels.get(f"{OWNER}.run", ""))
    except ValueError:
        return False
    return project == labels.get("com.docker.compose.project") and int(expires) <= now


def docker(*args, env=None):
    return subprocess.run(["docker", *args], env=env, check=True, text=True, stdout=subprocess.PIPE).stdout.strip()


def start(args):
    run = uuid.uuid4().hex[:12]
    env = preview_env(args.pr, args.ref, args.image, args.ttl_minutes, int(time.time()), run)
    if not 1 <= args.port <= 65535:
        raise ValueError("App port must be between 1 and 65535")
    if docker("network", "inspect", "--format", "{{.Internal}}", "nixos-verify-previews") != "true":
        raise ValueError("Enable the browser sidecar and its internal preview network first")
    docker("pull", args.image)
    # Inspect only the required fields. Image configuration may contain unrelated environment values.
    revision = docker("image", "inspect", "--format", '{{index .Config.Labels "org.opencontainers.image.revision"}}', args.image)
    volumes = json.loads(docker("image", "inspect", "--format", "{{json .Config.Volumes}}", args.image))
    if revision != args.ref or volumes:
        raise ValueError("The image must declare the requested OCI revision and no Docker volumes")
    env["PREVIEW_EXPIRES_AT"] = str(int(time.time()) + args.ttl_minutes * 60)
    docker("compose", "--project-name", env["PREVIEW_PROJECT"], "-f", str(TEMPLATE),
           "--profile", "preview", "up", "-d", env=dict(os.environ, **env))
    print(f"http://{env['PREVIEW_PROJECT']}:{args.port}")


def reap():
    now = int(time.time())
    ids = docker("container", "ls", "--all", "--quiet", "--no-trunc", "--filter", f"label={OWNER}=v1")
    failures = 0
    for container_id in ids.splitlines():
        if not re.fullmatch(r"[0-9a-f]{64}", container_id):
            continue
        try:
            labels = json.loads(docker("container", "inspect", "--format", "{{json .Config.Labels}}", container_id))
            if is_expired_preview(container_id, labels, now):
                docker("container", "rm", "--force", container_id)
                print(f"Reaped {labels['com.docker.compose.project']}")
        except subprocess.CalledProcessError:
            failures += 1
    if failures:
        raise ValueError(f"Preview cleanup encountered {failures} Docker errors")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    launch = commands.add_parser("up")
    launch.add_argument("--pr", required=True, type=int)
    launch.add_argument("--ref", required=True)
    launch.add_argument("--image", required=True)
    launch.add_argument("--port", required=True, type=int)
    launch.add_argument("--ttl-minutes", type=int, default=60)
    commands.add_parser("reap")
    args = parser.parse_args()
    try:
        if args.command == "up":
            start(args)
        else:
            reap()
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
