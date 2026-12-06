"""Reaching the hosts uv downloads from, and seeing who signed their certificates.

A `uv sync` that fails on a student's machine fails for one of three reasons
almost every time: nothing here can reach the internet at all, this one host is
blocked, or something on the machine is opening the encrypted connection on its
way past and signing it again with a certificate of its own.

Antivirus products do the third deliberately, so that they can read what is
inside. Under pixi that was fatal, because pixi carried its own list of
certificate authorities and nothing could install itself into it. uv is told to
use the operating system's list instead (`system-certs` in the course folder's
pyproject.toml, and `--system-certs` on every uv command `im` runs), and an
antivirus that intercepts traffic puts its own authority into exactly that
list. So interception on its own no longer stops uv. It still matters in three
places, which is why this module still asks:

  - when the product's authority is NOT in the system list (a half-installed
    antivirus, a campus proxy, a captive portal), uv refuses too;
  - `uvx` does not read the course folder's settings, so a `uvx` command typed
    without `--system-certs` is refused where `uv sync` is not;
  - the Python that runs `im` checks certificates its own way. On Windows that
    is the system list too. On a Mac a uv-managed Python reads the fixed file
    /etc/ssl/cert.pem, which knows nothing of what an antivirus added to the
    Keychain, so `im get` and `im update` can be refused on a Mac where uv sails
    through.

The connections below are opened by this Python, so they answer the third
question. The last thing this module does is make uv itself fetch something and
watch what happens, which answers the first: whether the program that builds
the environment can download.
"""

from __future__ import annotations

import os
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

# What a course environment actually downloads from. Packages come from PyPI:
# the index from pypi.org and the files themselves from files.pythonhosted.org.
# The Python uv installs is a python-build-standalone release on GitHub, which
# github.com redirects to one of the two asset hosts after it; which one has
# changed before, so both are asked.
HOSTS = (
    "pypi.org",
    "files.pythonhosted.org",
    "github.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
)

# How a single host turned out. One of these per host, and the doctor decides
# which of them is worth interrupting a student for.
REACHED = "reached"           # connected, and a public authority signed it
INTERCEPTED = "intercepted"   # something signed it that should not have
UNVERIFIED = "unverified"     # the certificate did not verify at all
UNKNOWN_CA = "unknown-ca"     # it verified, but not by an authority we know
UNRESOLVED = "unresolved"     # the name could not be looked up
UNREACHABLE = "unreachable"   # the name resolved, the connection did not happen

# Products that put themselves in the middle of an encrypted connection, by the
# name they sign with. Matching one of these is not a guess: the certificate
# for pypi.org says, in writing, that this product issued it.
INTERCEPTORS = {
    "kaspersky": "Kaspersky",
    "eset": "ESET",
    "avast": "Avast",
    "avg": "AVG",
    "bitdefender": "Bitdefender",
    "sophos": "Sophos",
    "mcafee": "McAfee",
    "norton": "Norton",
    "symantec web": "Symantec Web Security",
    "trend micro": "Trend Micro",
    "f-secure": "F-Secure",
    "gdata": "G DATA",
    "g data": "G DATA",
    "eset ssl filter": "ESET",
    "dr.web": "Dr.Web",
    "malwarebytes": "Malwarebytes",
    "webroot": "Webroot",
    "zscaler": "Zscaler",
    "netskope": "Netskope",
    "fortinet": "FortiGate",
    "fortigate": "FortiGate",
    "palo alto": "Palo Alto Networks",
    "blue coat": "Blue Coat",
    "bluecoat": "Blue Coat",
    "forcepoint": "Forcepoint",
    "websense": "Forcepoint",
    "sonicwall": "SonicWall",
    "cisco umbrella": "Cisco Umbrella",
    "untangle": "Untangle",
    "kerio": "Kerio",
    "squid": "a Squid proxy",
    "mitmproxy": "mitmproxy",
    "charles proxy": "Charles Proxy",
    "fiddler": "Fiddler",
}

# Authorities that sign for the real internet. This list exists only so that a
# certificate signed by something nobody recognises can be mentioned quietly,
# rather than called antivirus with no evidence. Missing an authority here
# costs a student one sentence of "this looks unusual", so it is allowed to be
# incomplete in a way the list above is not.
PUBLIC_AUTHORITIES = (
    "digicert", "let's encrypt", "isrg", "sectigo", "comodo", "amazon",
    "google trust services", "globalsign", "godaddy", "starfield",
    "cloudflare", "entrust", "identrust", "baltimore", "usertrust",
    "microsoft", "apple", "actalis", "buypass", "zerossl", "ssl.com",
    "certum", "thawte", "verisign", "geotrust", "rapidssl", "harica",
    "quovadis", "swisssign", "trustwave", "wisekey", "e-tugra", "firmaprofesional",
)


@dataclass
class Probe:
    """One host, asked once."""

    host: str
    outcome: str
    issuer: str | None = None
    vendor: str | None = None
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.outcome == REACHED


def interceptor(issuer: str | None) -> str | None:
    """The product that signed this certificate, if it is one we recognise."""
    if not issuer:
        return None
    lowered = issuer.lower()
    for fragment, name in INTERCEPTORS.items():
        if fragment in lowered:
            return name
    return None


def public_authority(issuer: str | None) -> bool:
    """Whether the name that signed this certificate signs for the real internet."""
    if not issuer:
        return False
    lowered = issuer.lower()
    return any(fragment in lowered for fragment in PUBLIC_AUTHORITIES)


def issuer_of(certificate) -> str | None:
    """The organisation named on a certificate, falling back to its common name."""
    if not certificate:
        return None
    named = dict(pair for part in certificate.get("issuer", ()) for pair in part)
    return named.get("organizationName") or named.get("commonName")


def probe_host(host: str, timeout: float = 6.0) -> Probe:
    """Open one TLS connection to `host` and report what came back.

    Nothing is sent and nothing is downloaded: the handshake alone answers both
    questions, whether the host can be reached and who vouches for it.
    """
    try:
        socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)
    except socket.gaierror as error:
        return Probe(host, UNRESOLVED, error=str(error))

    context = ssl.create_default_context()
    try:
        with socket.create_connection((host, 443), timeout=timeout) as raw:
            with context.wrap_socket(raw, server_hostname=host) as secure:
                issuer = issuer_of(secure.getpeercert())
    except ssl.SSLCertVerificationError as error:
        return Probe(host, UNVERIFIED, error=error.verify_message or str(error))
    except ssl.SSLError as error:
        return Probe(host, UNVERIFIED, error=str(error))
    except socket.timeout:
        return Probe(host, UNREACHABLE, error="it did not answer in time")
    except OSError as error:
        return Probe(host, UNREACHABLE, error=str(error))

    vendor = interceptor(issuer)
    if vendor is not None:
        return Probe(host, INTERCEPTED, issuer=issuer, vendor=vendor)
    if not public_authority(issuer):
        return Probe(host, UNKNOWN_CA, issuer=issuer)
    return Probe(host, REACHED, issuer=issuer)


def probe_all(hosts=HOSTS, timeout: float = 6.0) -> list[Probe]:
    """Every host at once, so the whole question costs one host's worth of waiting."""
    hosts = list(dict.fromkeys(hosts))
    if not hosts:
        return []
    with ThreadPoolExecutor(max_workers=len(hosts)) as pool:
        return list(pool.map(lambda host: probe_host(host, timeout), hosts))


# What uv is asked to fetch. Resolving one tiny package from PyPI is the
# cheapest thing uv does that has to go to the network: the package's index
# page from pypi.org and its metadata from files.pythonhosted.org, a few
# kilobytes in all, into a cache thrown away afterwards so that nothing can be
# answered out of a file uv already had. `iniconfig` is a pure-Python package
# with no dependencies, so the answer never depends on the platform.
#
# The other candidates were tried and rejected. `uv lock` and `uv pip compile`
# without `--python` both refuse to start on a machine with no Python uv can
# find, which is precisely the machine whose first `uv sync` failed. `uv python
# list` answers from a list compiled into uv and never touches the network.
# Handing `--python` the interpreter running `im` gets round the first problem:
# whatever is running this has a Python.
PROBE_REQUIREMENT = "iniconfig\n"
UV_PROBE = ("pip", "compile", "-", "--no-config", "--no-header", "--quiet",
            "--color", "never", "--no-python-downloads")

# The flag that makes uv use the operating system's certificates. It was called
# `--native-tls` before uv 0.11.
SYSTEM_CERTS = "--system-certs"
OLD_SYSTEM_CERTS = "--native-tls"

# How that attempt turned out.
DOWNLOADED = "downloaded"     # uv's own downloads work, and that settles it
REFUSED = "refused"           # a certificate uv would not accept
STOPPED = "stopped"           # the connection did not happen at all
SLOW = "slow"                 # it was still trying when we stopped waiting
PUZZLING = "puzzling"         # it failed for a reason this does not recognise
NOT_TRIED = "not-tried"       # uv is not here, or the internet was not asked

# The words uv uses when a certificate is the problem. uv says "invalid peer
# certificate: UnknownIssuer" (or, with system certificates on a Mac, "... is
# not trusted") when something it does not trust has signed the connection.
REFUSED_WORDS = ("certificate", "unknownissuer", "self-signed", "self signed",
                 "handshake", "tls", "webpki", "not trusted")

# And when the connection never happened. Both lists are read after the fact,
# so a message that matches neither is reported rather than guessed at.
STOPPED_WORDS = ("connect error", "connection refused", "connection reset",
                 "connection closed", "dns error", "failed to lookup",
                 "no such host", "timed out", "timeout", "os error",
                 "error sending request", "proxy", "network is unreachable",
                 "failed to fetch")


@dataclass
class Download:
    """uv's own attempt at one download, and what it said about it."""

    outcome: str
    lines: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.outcome == DOWNLOADED

    @property
    def failed(self) -> bool:
        """Whether uv could not download, as opposed to could not be asked."""
        return self.outcome in (REFUSED, STOPPED, SLOW)


def readable(output: str, keep: int = 4) -> list[str]:
    """uv's error without its prefixes, innermost cause last.

    uv writes an error as a first line and a column of `cause:` lines under it,
    each one a layer further in. The cause that explains anything is at the
    bottom, so it is the bottom that is kept. The box-drawing characters are
    still stripped, for whichever tool draws its errors as a tree next.
    """
    lines: list[str] = []
    for raw in output.splitlines():
        line = raw.strip()
        for prefix in ("Error:", "error:", "Caused by:", "cause:"):
            if line.startswith(prefix):
                line = line[len(prefix):]
                break
        line = line.lstrip("×│├└╰┌─▶ ").strip()
        if not line or line.startswith(("Using channels", "hint:")):
            continue
        # A url that was wrapped: put it back together rather than reporting
        # half of one on a line of its own.
        if lines and lines[-1].count("(") > lines[-1].count(")"):
            lines[-1] += line
            continue
        lines.append(line)
    return lines[-keep:]


def uv_download(executable=None, python=None, timeout: float = 45.0,
                system_certs: str = SYSTEM_CERTS) -> Download:
    """Make uv itself fetch one small thing from PyPI, and report how that went.

    This is the check that asks the question in the student's own terms. The
    probes above are this Python reaching a host, and this Python does not check
    certificates the way uv does (see the module docstring), so its getting
    through, or not, is evidence about `im` rather than about `uv sync`.

    uv is given the operating system's certificates, the same as the course
    folder gives it, and a cache of its own that is thrown away afterwards, so
    that it has to go to the network and so that `im doctor` leaves nothing
    behind. Retries are cut to one: uv retries three times by default, which on
    a blocked network is most of a minute spent learning what the first try
    already said.
    """
    if executable is None:
        return Download(NOT_TRIED)
    python = python or sys.executable

    # Emptied by hand rather than by TemporaryDirectory, because its own
    # cleanup raises OSError, and on Windows a cache uv has just written is
    # exactly where a file left open turns up. That would mean answering "uv
    # could not even start" on the strength of a download that had succeeded.
    cache = tempfile.mkdtemp(prefix="im-doctor-")
    try:
        finished = subprocess.run(
            [str(executable), *UV_PROBE, "--python", str(python),
             "--cache-dir", cache, system_certs],
            input=PROBE_REQUIREMENT, capture_output=True, text=True, timeout=timeout,
            env=dict(os.environ, UV_HTTP_RETRIES="1", UV_NO_PROGRESS="1",
                     NO_COLOR="1"),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired:
        return Download(SLOW, [f"it was still trying after {timeout:.0f} seconds"])
    except (OSError, subprocess.SubprocessError) as error:
        return Download(NOT_TRIED, [str(error)])
    finally:
        shutil.rmtree(cache, ignore_errors=True)

    if finished.returncode == 0:
        return Download(DOWNLOADED)

    said = f"{finished.stderr or ''}\n{finished.stdout or ''}"
    lines = readable(said)
    lowered = said.lower()
    if any(word in lowered for word in REFUSED_WORDS):
        return Download(REFUSED, lines)
    if any(word in lowered for word in STOPPED_WORDS):
        return Download(STOPPED, lines)
    return Download(PUZZLING, lines)


def clock_offset(host: str, timeout: float = 6.0) -> float | None:
    """How far this machine's clock is from a host's, in seconds, or None.

    A clock that is days out makes every certificate look either not valid yet
    or long expired, and the resulting error talks about certificates rather
    than about the clock, which sends students hunting in the wrong place.
    """
    request = urllib.request.Request(
        f"https://{host}/", method="HEAD",
        headers={"User-Agent": "instructing-machines"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            stamp = response.headers.get("Date")
    except urllib.error.HTTPError as error:      # a 404 still carries the time
        stamp = error.headers.get("Date") if error.headers else None
    except Exception:                            # best effort; never the point
        return None
    if not stamp:
        return None
    try:
        theirs = parsedate_to_datetime(stamp)
    except (TypeError, ValueError):
        return None
    if theirs.tzinfo is None:
        theirs = theirs.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - theirs).total_seconds()
