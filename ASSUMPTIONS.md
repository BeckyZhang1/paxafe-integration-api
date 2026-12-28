# Mapping assumptions

The API validates a Tive report and the [worker](app/worker.py) creates a [sensor and location pair](app/tive.py). [Mapping version 3](app/worker.py) is recorded on the completed event.

| ID | Mapping question | Decision at a glance |
|---|---|---|
| I1 | [Who owns a report?](#i1-which-account-owns-a-report) | The authenticated key determines the account. |
| I2 | [Which device reported?](#i2-which-device-reported) | Use the top-level tracker even if the shipment differs. |
| T1 | [What time is valid?](#t1-which-time-wins) | Prefer milliseconds in the configured window. Confirm seconds with UTC. |
| M1 | [Which temperature counts?](#m1-which-temperature-becomes-the-sensor-reading) | Use primary Celsius. Preserve null and flag sentinel values. |
| M2 | [How are values rounded?](#m2-how-are-measurements-rounded) | Round decimal ties away from zero at the precision of each field. |
| L1 | [How is accuracy classified?](#l1-how-is-location-accuracy-classified) | High at 0–50 m, Medium above 50 and up to 200 m, Low above 200 m. |
| L2 | [Which addresses can be split?](#l2-how-are-coordinates-sources-and-addresses-mapped) | Preserve the full address and extract known US and UK components. |
| Q1 | [Which input defects are recoverable?](#q1-which-values-can-the-api-repair) | Convert bounded numeric strings and flag invalid nullable fields. |
| Q2 | [Which reports need a warning?](#q2-when-does-a-report-conflict-with-device-history) | Check time, conflicts and movement against committed readings. |
| S1 | [Which resends match?](#s1-what-counts-as-a-duplicate) | Compare the original JSON within one account and provider. |
| S2 | [What expires?](#s2-how-long-are-reports-kept) | Accepted events stay. Rejection evidence expires in worker batches. |
| H1 | [Can delivery continue during a pause?](#h1-what-happens-when-the-worker-stops) | The API saves valid reports and the worker resumes on restart. |

## Identity
### I1. Which account owns a report?
**Decision.** Use the authenticated account when `AccountId` is missing. An explicit value must be a signed 64-bit integer. Invalid input returns 422. A valid but different account returns 403 before deduplication. Looking up another account’s event returns 404.<br>**Why.** The key identifies the sender’s account.<br>**Cost.** One report without an account can enter two accounts.<br>**Change if** the provider signs tenant claims. [Authentication and ownership](app/main.py)

### I2. Which device reported?
**Decision.** Map top-level `DeviceId` (15 digits) to `device_imei` and nonblank `DeviceName` to `device_id`. A missing top-level identifier fails with 422. A different `Shipment.DeviceId` adds `SHIPMENT_DEVICE_MISMATCH`. Both readings use provider `Tive` and type `Active`.<br>**Why.** Reports can name a tracker that differs from the shipment record.<br>**Cost.** A name alone cannot recover the IMEI.<br>**Change if** a registry can resolve names uniquely.

## Time
### T1. Which time wins?
**Decision.** Read `EntryTimeEpoch` in milliseconds. The default window includes 2000-01-01 UTC and excludes 2100-01-01 UTC. If a valid `EntryTimeUtc` disagrees, keep the milliseconds and add `UTC_MISMATCH`. For an epoch outside that window, multiply by 1,000 only if the result falls inside it and matches UTC to the millisecond. Add `SECONDS_TO_MS` on conversion. An unconfirmed epoch or malformed UTC returns 422. [Window settings](README.md#configuration)<br>**Why.** `EntryTimeEpoch` normally contains milliseconds.<br>**Cost.** A tracker sending seconds without corroboration loses that report at intake.<br>**Change if** Tive specifies the unit by firmware version.

## Measurements
### M1. Which temperature becomes the sensor reading?
**Decision.** Read the primary value from `Temperature.Celsius`. The field must be present and may be null. The sentinel values 327.67 and −32768 map to null with `SUSPICIOUS_TEMPERATURE`. Either sentinel on the probe adds `SUSPICIOUS_PROBE` without replacing the primary reading. Keep other Celsius values. Warn with `IMPLAUSIBLE_TEMPERATURE` below −90 °C or above 100 °C by default. Both endpoints are allowed. [Temperature tests](tests/test_revision.py)<br>**Why.** A probe can measure a different object.<br>**Cost.** A real extreme could match a sentinel.<br>**Change if** firmware error codes are documented.

### M2. How are measurements rounded?
**Decision.** Round decimal ties away from zero. Use two places for Celsius and cellular signal, one for humidity and light, three for acceleration axes and reported magnitude, and whole meters for accuracy. For example, 4.625 becomes 4.63 and −1.005 becomes −1.01. Preserve zero and null.

**Why.** The supplied examples define the intended precision.<br>**Cost.** Rounding loses precision.<br>**Change if** the output contract specifies field-level precision.

## Location
### L1. How is location accuracy classified?
**Decision.** Classify `Location.Accuracy.Meters` before rounding the output. For example, 50.1 m displays as 50 m with `Medium` accuracy. A radius of 200.5 m displays as 201 m with `Low` accuracy. [Boundary tests](tests/test_tive.py)

| Radius in meters | Category | Saved meters | Warning |
|---|---|---|---|
| 0 to 50, inclusive | `High` | Rounded meters | None |
| Over 50 to 200 inclusive | `Medium` | Rounded meters | None |
| Above 200 | `Low` | Rounded meters | None |
| Below 0 | `null` | `null` | `NEGATIVE_ACCURACY` |
| Missing or null | `null` | `null` | None |
| Malformed value | `null` | `null` | See below |

The output field `location_accuracy_category` uses the original radius. `location_accuracy` stores the rounded meters. A malformed value such as `"unknown"` adds `INVALID_OPTIONAL:Location.Accuracy.Meters`.

**Why.** `Location.Accuracy.Meters` is an uncertainty radius. Smaller values indicate a more precise fix.<br>**Cost.** The displayed integer alone cannot reproduce the category.<br>**Change if** the contract requires classification after rounding.

### L2. How are coordinates, sources and addresses mapped?
**Decision.** Keep latitude in [−90, 90] and longitude in [−180, 180], inclusive. Reject invalid coordinates with 422. Keep the full address text in `full_address`. For `City, ST 12345, USA`, optionally preceded by a street, extract locality, state, ZIP or ZIP+4 and country. For `City, UK`, extract locality and country. The street field stays null even if the address contains a street. Unrecognized text leaves the components null. An absent address maps to null. Map `gps` to `GPS`, `wifi` to `WiFi` and `cell` to `Cellular`. An absent method leaves the source null.

**Why.** The input lacks reliable street boundaries.<br>**Cost.** Some addresses remain unstructured.<br>**Change if** structured components arrive.

## Data quality
### Q1. Which values can the API repair?
**Decision.** Trim and parse numeric strings in schema-defined number fields with up to 100 significant digits and an absolute adjusted exponent of at most 100. Integer fields require integral values. Add `COERCED_STRING` once. Keep `AccountId` and `EntryTimeEpoch` strict. Replace invalid nullable fields with null and add `INVALID_OPTIONAL:<path>`, except for primary Celsius. A nonnumeric primary Celsius value fails validation. Reject remaining validation errors with 422. Store the original values on the event.

**Why.** A measurement may arrive as text, as in sample 8.<br>**Cost.** Clients must read warnings to distinguish missing values from repairs.<br>**Change if** the provider enforces strict types.

### Q2. When does a report conflict with device history?
**Decision.** [Device checks](app/quality.py) add warnings to the new report and keep both readings. For movement, compare with the latest committed fix at a strictly earlier device time for the same account and IMEI.

| Warning | Trigger |
|---|---|
| `FUTURE_TIMESTAMP` | Device time is more than 24 hours after receipt. |
| `CONFLICTING_READING` | Another committed report has the same normalized device time and a different fingerprint. |
| `IMPOSSIBLE_MOVEMENT` | Distance from the latest earlier point, less both rounded radii and floored at zero, exceeds elapsed hours × 1,000 km/h by default. Missing radii count as zero. |

**Why.** Only reports already committed for this account and IMEI can inform a new warning.<br>**Cost.** Late reports leave stored warnings unchanged.<br>**Change if** the consumer needs warnings recomputed in timestamp order.

## Storage
### S1. What counts as a duplicate?
**Decision.** [Intake](app/inbox.py) hashes compact, key-sorted UTF-8 JSON before measurement cleanup. The account, provider and SHA-256 fingerprint form the unique key. A match returns the original ID. [HTTP responses](README.md#api) depend on its current status. A correction gets a new ID. A changed field, including an otherwise unused one, can change the hash. Whitespace between JSON tokens and the order of object keys do not affect it.

**Why.** The provider supplies no immutable report ID.<br>**Cost.** A missing account field and an explicit account can yield different IDs.<br>**Change if** Tive supplies a stable ID and revision number.

### S2. How long are reports kept?
**Decision.** Accepted JSON has no scheduled deletion. Each active [worker](app/worker.py) checks for expired authenticated rejections on startup and hourly, deleting up to 500 per pass. The default cutoff is 30 days.

**Why.** Operators need the input to explain a mapping.<br>**Cost.** Storage grows and deletion can lag while the worker is off.<br>**Change if** the data owner sets a deletion deadline.

## Hosting
### H1. What happens when the worker stops?
**Decision.** New reports return HTTP 202 once committed. The worker resumes pending work on [restart](DEPLOYMENT.md#start-and-stop) without a resend. Expired claims follow the [recovery rules](DESIGN.md#reliability).

**Why.** The API and PostgreSQL remain available.<br>**Cost.** Time to completion depends on worker uptime.<br>**Change if** the service requires continuous delivery.
