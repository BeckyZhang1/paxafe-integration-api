# Mapping assumptions

This file records the choices the Tive input schema and the two PAXAFE output schemas leave open.
The worker writes mapping version `3` to the event that owns both readings.

| ID | Question | Decision |
|---|---|---|
| I1 | Who owns a report? | The key determines ownership. |
| I2 | Which device reported? | Use the top-level tracker. |
| T1 | Which time wins? | Prefer plausible milliseconds. |
| M1 | Which temperature counts? | Use the primary Celsius field. |
| M2 | How precise are the readings? | Round decimal ties away from zero. |
| L1 | What does accuracy mean? | Classify the original radius in meters. |
| L2 | How much address text can we parse? | Extract only known formats. |
| Q1 | Which defects can we repair? | Convert bounded numbers and flag invalid optional values. |
| Q2 | What happens to conflicting points? | Keep both and warn on the later commit. |
| S1 | What counts as a duplicate? | Compare the original JSON within each account and provider. |
| S2 | How long does evidence survive? | Accepted events stay, rejected bodies expire. |
| H1 | What happens during downtime? | The web service can queue work independently. |

## Identity

- **I1 · Question** What if `AccountId` is absent or differs from the key?
- **Decision** Inherit the account when absent. Reject a mismatch with 403 before duplicate detection. A lookup from another account returns 404.
- **Why** The key establishes ownership.
- **Cost** A report with no account can enter two independent accounts.
- **Change if** Tive signs account claims.

- **I2 · Question** What if the shipment lists a different device?
- **Decision** Map the top-level 15-digit `DeviceId` to `device_imei` and `DeviceName` to `device_id`. Warn on shipment mismatch. Missing identity returns 422.
- **Why** One shipment can use several trackers.
- **Cost** A name alone cannot recover the IMEI.
- **Change if** a device registry guarantees a unique match.

## Time

- **T1 · Question** What if the epoch looks like seconds or disagrees with UTC?
- **Decision** Use in-range milliseconds and warn on UTC mismatch. Multiply seconds by 1,000 only if the UTC value confirms the result. Otherwise return 422 for an out-of-window epoch. Warn when device time exceeds receipt by more than 24 hours.
- **Why** A wrong unit shifts the reading by decades.
- **Cost** Unconfirmed seconds fail intake.
- **Change if** the provider specifies units per device generation.

## Measurements

- **M1 · Question** What if the primary reading is null, extreme or different from the probe?
- **Decision** Map `Temperature.Celsius` alone. Preserve null. Convert 327.67 and −32768 to null with a warning. Probe sentinels only warn. Keep other out-of-bounds values with a warning.
- **Why** The probes may measure different objects.
- **Cost** A real extreme could resemble a sentinel.
- **Change if** firmware documents its error codes.

- **M2 · Question** How should the worker handle a value halfway between display units?
- **Decision** Round decimal ties away from zero. Use two places for Celsius and dBm, one for humidity and lux, and three for acceleration. Keep zero and preserve the reported magnitude.
- **Why** This matches the example outputs.
- **Cost** Small differences disappear in the readings.
- **Change if** a contract specifies different precision.

## Location

- **L1 · Question** What if accuracy is 50.4 meters or negative?
- **Decision** Use High through 50, Medium through 200 and Low above 200 before rounding. Negative accuracy becomes null with a warning. Preserve coordinates and map gps, wifi and cell to GPS, WiFi and Cellular.
- **Why** Classification uses the supplied radius.
- **Cost** A displayed 50 can be Medium.
- **Change if** the contract specifies rounded thresholds.

- **L2 · Question** Can the worker split any formatted address?
- **Decision** Keep the full text and extract recognized US and UK components. Leave street and unknown fields null.
- **Why** Commas alone cannot identify streets reliably.
- **Cost** Some addresses remain unstructured.
- **Change if** structured fields arrive.

## Data quality

- **Q1 · Question** What if a measurement is a numeric string or an optional field is invalid?
- **Decision** Convert bounded numeric strings with a warning. Keep account and epoch types strict. Replace invalid nullable fields with null and warn by path, except for primary Celsius. Reject remaining schema errors with 422.
- **Why** Sample 8 contains recoverable measurements.
- **Cost** Consumers must inspect warnings to distinguish missing and invalid values.
- **Change if** Tive guarantees strict types.

- **Q2 · Question** Can two readings disagree or imply implausible travel?
- **Decision** Warn on a different report at the same normalized time. Compare movement to the latest earlier committed point for this account and IMEI. Subtract both accuracy radii from spherical distance, floor at zero and compare with the speed threshold times elapsed hours. Missing radii count as zero.
- **Why** Position uncertainty can explain a jump.
- **Cost** Late arrivals can change which warnings appear.
- **Change if** historical warnings must be recomputed in device order.

## Storage

- **S1 · Question** Does an edited report replace the first one?
- **Decision** Hash compact, sorted JSON within account and provider. A duplicate returns the same ID. An edit can create a new event even at the same device time.
- **Why** The incoming contract lacks an immutable report ID.
- **Cost** Omission versus an explicit account can produce two records.
- **Change if** the provider supplies stable identities and revisions.

- **S2 · Question** How long can operators inspect a failed submission?
- **Decision** Keep accepted JSON indefinitely. The worker deletes expired authenticated rejection records in bounded passes. See [retention settings](README.md#configuration).
- **Why** Originals explain mapping decisions.
- **Cost** Storage grows and purge waits while stopped.
- **Change if** the data owner sets a deletion deadline.

## Hosting

- **H1 · Question** Will the API accept reports while the worker is stopped?
- **Decision** Return 202 after a successful new commit. Resume processing automatically when the worker restarts.
- **Why** The sender can finish delivery while the database holds pending reports.
- **Cost** Processing latency depends on [worker availability](DEPLOYMENT.md#start-and-stop).
- **Change if** the service needs continuous delivery.
