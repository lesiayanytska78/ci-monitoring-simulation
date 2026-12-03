# Recording live plant data (OPC UA, MQTT)

`cimonitor record` reads the machine data a plant already publishes over the two
open industrial standards most plants have, **OPC UA** (IEC 62541) and **MQTT**
(OASIS, ISO/IEC 20922), and writes it in the CSV format of
[`input-format.md`](input-format.md). The files are then analysed exactly like a
CSV export:

```bash
pip install "ci-monitoring-simulation[connectors]"     # or [opcua] / [mqtt]
cimonitor record --config plant.yaml --check            # read every tag once, then exit
cimonitor record --config plant.yaml --out data/        # runs until Ctrl+C
cimonitor run --data data/ --report report.html
```

```
OPC UA server ─┐                         ┌─ data/2026-12-02/power.csv
               ├─► cimonitor record ──►  ├─ data/2026-12-02/events.csv   ──► cimonitor run ──► report.html
MQTT broker  ──┘     (read-only)         └─ data/2026-12-02/production.csv
```

**Try it without a plant:** `cimonitor record --demo` starts a local OPC UA server
that replays two days of the synthetic example week (two machines, known faults)
at 1800× speed, records it into `data/`, and prints the `cimonitor run` command.

## Read-only

The recorder only connects, browses, reads and subscribes. It has no code path that
writes to an OPC UA node, calls an OPC UA method or publishes an MQTT message; a
test (`tests/test_connectors.py`) checks the source for such calls. The only
module that writes OPC UA values is the demo, and it writes to its own in-process
server.

## The configuration file

An annotated example is in [`examples/plant.yaml`](https://github.com/lesiayanytska78/ci-monitoring-simulation/blob/main/examples/plant.yaml).

```yaml
timezone: Europe/Berlin               # plant time, used for file dates and shift times

sources:
  - name: line2
    type: opcua
    endpoint: opc.tcp://192.168.10.5:4840
    security: Basic256Sha256          # default; None only on an isolated test network
    username_env: CIMON_OPCUA_USER    # names of environment variables, never the secrets
    password_env: CIMON_OPCUA_PASS
    sampling_s: 1

  - name: broker
    type: mqtt
    host: mqtt.plant.local            # TLS on port 8883 by default
    username_env: CIMON_MQTT_USER
    password_env: CIMON_MQTT_PASS

machines:
  CNC-07:
    power:
      source: line2
      node: "ns=2;s=CNC07.Power.Total"
      unit: W
    state:
      source: line2
      node: "ns=2;s=CNC07.Program.Running"
      running: true                   # tag true -> job_start, false -> job_end
    units:
      source: line2
      node: "ns=2;s=CNC07.PartCounter"
      cumulative: true
    events:
      - source: line2
        node: "ns=2;s=CNC07.Maintenance.Done"
        on: {true: maintenance_done}

  CNC-12:
    power:
      - {source: broker, topic: plant/hall1/cnc12/power/spindle, channel: spindle, json_path: value, unit: W}
      - {source: broker, topic: plant/hall1/cnc12/power/aux, channel: auxiliary, json_path: value, unit: W}
    state:
      source: broker
      topic: plant/hall1/cnc12/mode
      mode: {AUTO_RUNNING: job_start, STOPPED: job_end, SETUP: changeover, OFF: off}

schedule:
  shift_starts: ["06:00", "14:00"]    # shift_start events: anchor candidates
```

### Sources

| Key | OPC UA | MQTT | Default | Meaning |
|---|---|---|---|---|
| `name`, `type` | ✓ | ✓ | — | a name for the source; `opcua` or `mqtt` |
| `endpoint` | ✓ | | — | `opc.tcp://host:port` |
| `security` | ✓ | | `Basic256Sha256` | also `Aes128Sha256RsaOaep`, `Aes256Sha256RsaPss`, or `None` (warns) |
| `security_mode` | ✓ | | `SignAndEncrypt` | or `Sign` |
| `certificate`, `private_key` | ✓ | | generated | the recorder's client certificate; if empty, one is created in `pki_dir` (default `~/.cimonitor/pki`) and the server administrator must trust it |
| `server_certificate` | ✓ | | — | pin the server's certificate |
| `mode` | ✓ | | `subscribe` | `poll` for servers without subscriptions (also the automatic fallback) |
| `sampling_s` | ✓ | | `1` | sampling interval |
| `queue_size` | ✓ | | `10` | server-side queue per node |
| `host`, `port` | | ✓ | —, 8883/1883 | broker address; port 8883 with TLS, 1883 without |
| `tls`, `ca_file` | | ✓ | `true`, system CAs | `tls: false` warns |
| `qos`, `client_id`, `keepalive_s` | | ✓ | `1`, random, `60` | |
| `username_env`, `password_env` | ✓ | ✓ | — | names of environment variables holding the credentials |
| `timeout_s` | ✓ | ✓ | `10` | connection timeout |

Usernames and passwords are never read from the file: a `username` or `password`
key is an error.

### Machines

Each machine has `power` (required) and optionally `state`, `units` and `events`.
Every entry names its `source` and either an OPC UA `node` (a node id such as
`ns=2;s=CNC07.Power`) or an MQTT `topic` (`+` and `#` wildcards allowed).

| Entry | Keys | What is written |
|---|---|---|
| `power` (one, or a list of sub-meters) | `unit: kW|W`, `scale`, `channel` (required with several entries) | `power.csv`, one row per value |
| `state` | `running: true|false` for a boolean tag, **or** `mode: {value: event}` | `events.csv`: `job_start`, `job_end`, `changeover`, `idle`, `off`, written when the state changes |
| `units` | `cumulative: true` for a part counter | `production.csv`: units per interval (counters are differenced; a counter going backwards is a reset) |
| `events` (list) | `on: {value: event}` | `events.csv` when the tag changes to a mapped value, e.g. `maintenance_done` |

MQTT entries may add `json_path` (dotted path to the value in a JSON payload, e.g.
`data.power`) and `time_path` (path to an ISO 8601 timestamp with offset, or epoch
seconds or milliseconds). Without `time_path`, the time of receipt is used.

In value maps, `OFF`, `ON`, `YES` and `NO` stay text (only `true` and `false` are
booleans), and matching ignores case.

### Recorder options

```yaml
recorder:
  hold_s: 60       # an unchanged power value is repeated at this interval
  flush_s: 10      # how often rows are written to disk
  clock: wall      # "data" for replays (time follows the data, not this computer)
```

## How values become rows

- **Timestamps** are the device's (OPC UA source timestamp, or the server
  timestamp if there is none; MQTT `time_path`), else the time of receipt. Files
  are written in plant time with the UTC offset.
- **Unchanged values.** OPC UA servers and many MQTT publishers report a value
  only when it changes. The recorder repeats the last power value every `hold_s`
  while the connection is up, so a machine standing still at a constant draw is
  not mistaken for missing data.
- **Lost connection.** The recorder reconnects with back-off (1 s up to 60 s). It
  writes nothing while disconnected, and values with bad quality are not
  recorded, so these periods appear as gaps (`NODATA`) in the analysis rather than
  as invented data.
- **Duplicates and out-of-order values** for the same power channel are dropped,
  so the files always pass the reader's duplicate check.
- **Files.** One folder per local day; rows are flushed every `flush_s`, so a crash
  loses at most those seconds.

## Checking a configuration

`cimonitor record --config plant.yaml --check` connects to every source, reads each
tag once (for MQTT: waits up to 10 s for a message, which is immediate for
retained topics), prints the values and exits with status 2 if any tag or topic
did not answer. Configuration errors are all listed at once, as with the CSV reader.

## Libraries and licences

The connector libraries are optional and installed separately:

| Extra | Library | Licence |
|---|---|---|
| `[opcua]` | asyncua | LGPL-3.0 (used unmodified, as a separately installed library) |
| `[mqtt]` | paho-mqtt | EPL-2.0 / EDL-1.0 (BSD-style) |
| both | PyYAML | MIT |

## Not included yet

Sparkplug B, OPC UA alarms & conditions, back-filling from a historian (OPC UA
HDA), and writing alarms back to an MES. They can follow if a plant needs them.
