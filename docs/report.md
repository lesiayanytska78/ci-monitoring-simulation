# Reading the report

`cimonitor run` writes one HTML file. It has no external dependencies, so it can be
e-mailed, archived or opened offline. This page explains what is in it.

## The signal both detectors watch

Both detectors watch the same signal: **energy per unit produced** (kWh/unit),
estimated over a rolling 15-minute window while the machine is producing. Without
unit counts, it is **energy per production hour**, the average power while
producing (kW). A fault adds energy without adding output, so the signal rises.

Grid carbon intensity is **not** part of detection, so a cleaner or dirtier grid
cannot raise an alarm. It is used only to express excess energy as CO₂e.

## The two detectors

**Conventional rolling-baseline detector.** Compares the signal with its own median
over the previous 60 minutes and alarms when it stays more than 25 % above it:
a *warning* after 3 minutes, *critical* after 9 minutes. This is how threshold
alarms in MES and energy-monitoring systems typically work. It reacts quickly to
sudden faults, but its baseline follows the signal, so a fault that grows slowly
enough is absorbed into the baseline and may never be flagged.

**Event-anchored detector.** Holds a **fixed** healthy baseline, set from the first
20 minutes of production after an *anchor event*, and accumulates the fractional
excess above it with a CUSUM:

- Anchors are `maintenance_done` events (always accepted: the machine is known to
  be healthy) and `shift_start` events (accepted only if the new baseline is not
  more than 15 % above the standing one, so a fault already present at shift
  start is not adopted as normal).
- Excess below the slack *k* = 10 % of the baseline is ignored; the alarm is
  raised when the accumulated excess reaches *h* (warning) or a higher *h*
  (critical).
- The default operating point (profile `real`) is *h* = 2.0 for warning and 4.0
  for critical. The papers' synthetic operating point (*h* = 1.0 / 2.0) is
  available as `--profile paper`; on real data it raises more false alarms.

Because its baseline does not follow the signal, slowly growing faults are not
absorbed. The price is that it depends on good anchor events: give it
`shift_start` and `maintenance_done` events if you can.

## Anomalies

An anomaly is a period in which at least one detector raised an alarm. Alarms
separated by less than 90 minutes of alarm-free production are grouped, because
the CUSUM restarts after every idle period and one persistent fault would
otherwise appear as many short alarms.

| Column | Meaning |
|---|---|
| Detected by | `both`, `event-anchored only` or `conventional only` |
| Event-anchored / Conventional | each detector's highest alarm level in the anomaly and its first alarm time |
| Excess | median excess over the event-anchored baseline, in % and in kW |
| Excess energy, CO₂e | estimated excess energy while producing during the anomaly, and the same as CO₂e |
| Channel | with sub-meters: the channel whose power rose most compared with the preceding production (indicative) |

A *conventional only* anomaly of a few minutes, with no event-anchored alarm, is
often a short spike rather than a fault. A long *event-anchored only* anomaly is
the case the event-anchored detector was designed for: a slow fault the rolling
baseline absorbed.

The excess figures are estimates against the machine's own reference, meant to
rank anomalies by cost, not to replace sub-metering.

## Detection limits on each machine

Every machine section states, from that machine's own data:

- **Event-anchored detector.** A sustained excess below *k* × baseline (10 %) is not
  detected, by construction, and the time to an alarm grows as the excess
  approaches that floor. The report gives the floor in the signal's unit and,
  roughly, in kW at the machine's typical production power.
- **Conventional detector.** It flags an excess above 25 % of its rolling baseline,
  held for at least 3 minutes, and can miss slowly building faults altogether.

These are the limits defined in the papers, applied to your data. A clean report
therefore means "no excess above these floors was seen", not "no excess at all".

## The chart

For each machine: the observed energy intensity while producing (median per
5-minute block), the event-anchored baseline (flat between anchors) and the
conventional rolling baseline. Below them, two strips show when each detector was
in warning or critical. A rolling baseline climbing together with the signal, while
the event-anchored baseline stays flat, is what an absorbed slow fault looks like.

## Data notes

Warnings about the input (gaps, coarse sampling, missing events, values that look
like watts) are listed at the top and in each machine's section. Read them: they
say where the analysis rests on weaker inputs.
