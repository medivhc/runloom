"""Authenticated Runloom calls must stay at the configured board endpoint."""

import urllib.error
import urllib.request


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # urllib otherwise converts POST to GET on 301/302/303 and copies
        # Authorization to the new origin. Never follow a board redirect.
        raise urllib.error.HTTPError(req.full_url, code, "Board redirect rejected", headers, fp)


def open_board(request, *, timeout):
    return urllib.request.build_opener(NoRedirect()).open(request, timeout=timeout)
