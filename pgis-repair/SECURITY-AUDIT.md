# Security Audit — §31

Per §31's instruction not to expose secrets in reports, this document names
**file:line locations** rather than restating credential values. The values are
already in the repository at those locations, which is itself the finding.

## S1. A hardcoded default Neo4j credential ships in the repository (CONFIRMED — critical)

`paper_consolidator/config.py:15` defines a `DEFAULT_NEO4J_PASSWORD` constant
and uses it as the fallback when `NEO4J_PASSWORD` is unset
(`config.py:58`, `:124`). **Any deployment that has not explicitly set
`NEO4J_PASSWORD` is therefore running on a credential published in a public
repository.** Operators should treat rotation as mandatory rather than
optional, and verify their own deployment using the checks below.

The constant appears in at least thirteen tracked locations:

| File | Line | Form |
|---|---|---|
| `paper_consolidator/config.py` | 15, 58, 124 | `DEFAULT_NEO4J_PASSWORD` constant + fallback default |
| `neo4j_viz/cosmos_server.py` | 22 | module-level literal, no env override |
| `neo4j_viz/compute_layout.py` | 11 | module-level literal, no env override |
| `neo4j_viz/docker-compose.yml` | 14 | `NEO4J_AUTH=neo4j/<default>` |
| `neo4j_viz/neo4j_importer.py` | 38 | `os.environ.get(..., <default>)` |
| `scripts/neo4j_maintenance.py` | 33 | `os.environ.get(..., <default>)` |
| `docker-compose.intel.yml` | 32, 63, 92, 108 | `${NEO4J_PASSWORD:-<default>}` ×4 |
| `installers/install_linux.sh` | 74 | printed setup instruction |
| `installers/install_mac.sh` | 67 | printed setup instruction |

### Why this is critical rather than untidy

Three properties compose into a real exposure:

1. The password is a **published constant**, readable by anyone.
2. **Bolt is commonly reachable beyond loopback.** `docker-compose` files in
   this repository publish 7687. Critically, a bridge-mode Docker port is
   DNAT'd through the `FORWARD` chain, which a host firewall's INPUT rules
   never see — such ports are governed only by explicit `DOCKER-USER` iptables
   rules, with no default-deny fallback. **A deployment that assumes ufw/
   firewalld is protecting Bolt is probably wrong.**
3. Neo4j Bolt authentication grants **read-write** access. There is no separate
   read-only credential (S2).

Together: anyone who can reach the Bolt port can obtain full read-write control
of the knowledge graph using a credential published on GitHub. This is not
hypothetical — the December 11 audit authenticated exactly this way, which is
how the weakness surfaced.

Operators should check their own exposure directly:

```bash
sudo iptables -L DOCKER-USER -n | grep -E '7687|7688|17687'
grep -r NEO4J_PASSWORD ~/.config/paper_processor/   # is it set at all?
```

### Remediation was applied inconsistently

`tests/test_pgis_security_hardening.py:140` asserts:

```python
assert not hasattr(pgis_config, "DEFAULT_NEO4J_PASSWORD")
```

So the `pgis` package *was* hardened — `pgis/config.py` raises
`SystemExit("NEO4J_PASSWORD is required ...")` rather than defaulting. But the
hardening stopped at the package boundary. `paper_consolidator` and every
`neo4j_viz` entry point still carry the default, and the test suite does not
assert the same property for them. `configs/pgis.env.example:6` and
`configs/pgis.service:10` both warn operators never to leave the default in
place, but nothing enforces it outside the `pgis` package — so the warning is
easy to miss and impossible to detect automatically.

### Remediation — requires operator authorization, NOT applied

Rotating this password breaks five running services simultaneously
(`pgis.service`, `paper-consolidator.service`, `cosmos-dashboard.service`,
`webgl-dashboard.service`, and any ad-hoc `neo4j_viz` script). It must be a
single coordinated change, so it is **deliberately left unapplied** here. The
procedure:

1. Generate a high-entropy password; write it to
   `~/.config/paper_processor/pgis.env` (already mode 0600).
2. Rotate inside Neo4j:
   ```
   docker exec -i paper-processor-neo4j cypher-shell -u neo4j -p '<old>' \
     "ALTER CURRENT USER SET PASSWORD FROM '<old>' TO '<new>';"
   ```
3. Convert `neo4j_viz/cosmos_server.py:22` and `neo4j_viz/compute_layout.py:11`
   from literals to `os.environ["NEO4J_PASSWORD"]` with no default, and add an
   `EnvironmentFile=` line to `cosmos-dashboard.service` and
   `webgl-dashboard.service`.
4. Delete the `DEFAULT_NEO4J_PASSWORD` fallback at `paper_consolidator/config.py`
   15/58/124, raising `SystemExit` as `pgis/config.py` already does.
5. Replace the `${NEO4J_PASSWORD:-<default>}` defaults in
   `docker-compose.intel.yml` with `${NEO4J_PASSWORD:?set NEO4J_PASSWORD}`.
6. Extend `tests/test_pgis_security_hardening.py` to assert the absence of a
   password default in `paper_consolidator.config` too, so the next hardening
   pass cannot miss it again.
7. `sudo systemctl restart pgis paper-consolidator cosmos-dashboard webgl-dashboard`.

Rotation does **not** invalidate the graph data, and step 1 is reversible until
step 2 runs.

## S2. `READ` access mode is not authorization (CONFIRMED)

§31 is correct that the driver's read-access mode provides no enforcement. The
deployed server is **Neo4j Kernel 2026.06.0 Community** (verified via
`CALL dbms.components()`), and Community Edition supports **neither** role-based
access control **nor** multiple named databases. There is consequently no way to
create a database-enforced read-only audit identity on this deployment.

`driver.session(default_access_mode="READ")` is a **routing hint**, honored
client-side to pick a cluster follower. On a single instance it restricts
nothing: the same session can run `CREATE`, `MERGE` or `DETACH DELETE`. Any
report describing audit access as "read-only" because of that flag is describing
a convention, not a control.

What *is* genuinely enforced, and should be credited as the real control:

- `ConsolidationStore(path, read_only=True)` opens SQLite with `mode=ro` in the
  URI (`pgis/consolidation_reader.py`), which the SQLite library enforces — a
  write attempt raises `SQLITE_READONLY`.
- PGIS's own HTTP surface is token-gated, and the write control plane at
  `/api/consolidation/control` additionally requires a separate
  `PGIS_CONTROL_TOKEN` and rejects proxied or non-localhost callers
  (`pgis/server.py:116-141`).

So PGIS already is the controlled read-only query interface §31 asks for. The
gap is that **direct Bolt access bypasses it entirely** (S1), which is what
makes S1 the priority rather than an auditing-convention issue.

Recommended, in preference order:

1. Fix S1. A rotated secret held only in a 0600 file removes the published-
   credential problem regardless of edition.
2. Narrow any `DOCKER-USER` ACCEPT rule for the Bolt ports to the specific hosts
   that need them. In a single-host deployment PGIS, the consolidator and both
   dashboards all reach Neo4j over loopback, so a subnet-wide rule may serve
   nothing in use — worth confirming before narrowing.
3. Route all external audit traffic through PGIS's authenticated endpoints
   rather than Bolt, and document that as the supported path.
4. Treat Enterprise Edition (for a real read-only role) as the only way to get
   database-enforced separation, and say so plainly rather than implying the
   current setup has it.

## S3. Things checked and found sound

- `~/.config/paper_processor/pgis.env` is mode `0600`, `pgis.token` mode `0600`,
  and the containing directory `0700`.
- `_verify_auth` uses `hmac.compare_digest` on UTF-8 bytes and refuses the
  localhost bypass whenever any proxy header is present
  (`pgis/server.py:99-114`) — both correct.
- `PGIS_ALLOW_UNAUTH_LOCALHOST` is present in the environment file but resolves
  falsy, so the deployment challenges even loopback callers. Verified by
  observing 401s from `127.0.0.1`.
- `/health` is unauthenticated but returns only `{"status","service"}`, with the
  tool manifest behind authenticated `/api/capabilities`.
- The new `ConsolidationStore.get_row_by_id` added in this repair takes table and
  column names from a fixed allowlist and raises `ValueError` otherwise, since
  neither can be parameterized in SQL. Covered by
  `tests/test_exact_identity_resolution.py::test_exact_lookup_table_allowlist_rejects_arbitrary_tables`.
- No credential search beyond this project's own configuration was performed,
  and no authorization control was bypassed, per §31's scope limit.
