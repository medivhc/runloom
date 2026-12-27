"""Deployment-wide public test scope shared by the pilot, collector and API."""

import os
import re
import json
import hashlib


def scope():
    project = os.getenv("RUNLOOM_WEB_PROJECT", "nexus-next")
    module = os.getenv("RUNLOOM_WEB_MODULE", "questions")
    function = os.getenv("RUNLOOM_WEB_FUNCTION", "secondsLeft")
    if (
        not re.fullmatch("[A-Za-z0-9_-]{1,80}", project)
        or not re.fullmatch("[A-Za-z0-9_-]{1,80}", module)
        or not re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_$]{0,79}", function)
    ):
        raise ValueError("Invalid public test configuration")
    key = hashlib.sha256(json.dumps([project, module, function]).encode()).hexdigest()
    return dict(
        project=project,
        module=module,
        function=function,
        key=key,
        source="ingest/" + project + "-web",
    )


policy = scope()
