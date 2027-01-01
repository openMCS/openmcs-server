# reSIProcate

OpenMCS keeps reSIProcate in its fork, [github.com/openMCS/resiprocate](https://github.com/openMCS/resiprocate): the
upstream release with OpenMCS's patches as commits on a release branch, each build a tag.

| | |
|---|---|
| Branch | `openmcx-1.14`, from upstream's tag `resiprocate-1.14.0` (632e215) |
| Pinned | tag `openmcx-1.14.0-2` (commit `6e114d3cb` on branch `openmcx-1.14`), the tag of OpenMCS 2.0.0; between OpenMCS releases `main` pins a commit of `openmcx-1.14`, and the fork is tagged at the next release |
| Archive | `https://github.com/openMCS/resiprocate/archive/refs/tags/openmcx-1.14.0-2.tar.gz` |
| SHA-256 | `32500485c457e13761c5ee08b48c6871ecf815d9c23412d1da119ab0df3d7cae` (also in `dependencies/lock.json`, `build.sh` and `docker/Dockerfile.dev`/`.centos`) |

Licence: the Vovida Software License 1.0 (BSD-style, with a clause on the name "VOCAL") for rutil, the stack and DUM;
the bundled `rutil/dns/ares` is under the MIT-style c-ares licence. OpenMCS's commits are under the same licence.

The SIP stack of the SIP engine (`src/sip/`), which replaced pjproject (the migration plan and the prototype were removed on 2026-12-19; both are in the git
history up to commit d9206d7, `prototype/resiprocate/`). The
development image builds it (`docker/Dockerfile.dev`, into `/opt/resiprocate`; `docker/Dockerfile.centos` likewise).
`build.sh` downloads the pinned tag unless the work directory already has it, checks its SHA-256 and builds the static
rutil, resip and dum libraries with OpenSSL (repro, media, TURN, tests, popt, GeoIP and DTLS off), with the licence in
`share/doc/resiprocate`, which every image carries as `/usr/share/doc/openmcx/resiprocate-LICENSE.md`:

```sh
dependencies/resiprocate/build.sh /tmp/resiprocate /tmp/resiprocate-build
```

## OpenMCS's commits on `openmcx-1.14`

- `2843a5771` dum: a NOTIFY before the 2xx of its SUBSCRIBE creates the dialog. RFC 6665 section 4.1.2.4, "the
  subscriber MUST be prepared to receive NOTIFY requests before the SUBSCRIBE transaction has completed". DUM answered
  481 to such a NOTIFY (`DialogSet::dispatch` refused any NOTIFY with a To tag and no dialog), and the notifier then
  ended the subscription. With the commit, a NOTIFY for a dialog set that sent the SUBSCRIBE (or REFER) creates the
  dialog, from which `Dialog` makes the client subscription. Other NOTIFYs with a To tag and no dialog are still
  refused with 481. Not proposed upstream (decided 2026-11-22).
- `6e114d3cb` rutil: an A query takes the hosts file when no DNS server answers. The bundled ares ends a query with
  `ARES_ECONNREFUSED` when every server answered SERVFAIL, NOTIMP or REFUSED or could not be reached, and with
  `ARES_ETIMEOUT` when none answered; `DnsStub` took the hosts file for an A query only on the other failures. Docker's
  embedded DNS answers SERVFAIL for a single-label name it does not know, so a SIP core named only in a container's
  hosts file (`extra_hosts: sip-core`, tutorials 2 to 6, 9 and the agent tutorial) did not resolve, and the client
  answered its own REGISTER with 503. Both failures now take the hosts file as well.

## Changing the fork

1. Develop on a `test/` branch of the fork; a `test/` branch here may pin its commit.
2. Before `main` pins it, put the commit on `openmcx-1.14` (or, for a new upstream release, a new `openmcx-X.Y`
   branch from its tag with OpenMCS's commits cherry-picked onto it) and push it. These branches are never rewritten
   or deleted, so every commit `main` ever pinned stays downloadable.
3. Here: the full commit hash in `build.sh`, the URL, size and SHA-256 of its archive in `dependencies/lock.json`, and
   the `RESIPROCATE_*` arguments of `docker/Dockerfile.dev` and `docker/Dockerfile.centos`; the list of commits above;
   then rebuild the development image.
4. At an OpenMCS release, tag the pinned commit `openmcx-X.Y.Z-N` (N counts OpenMCS's releases of that upstream
   release) and pin the tag's archive. Tags are never moved.
