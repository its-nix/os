# Customer booking rehearsal

This local exercise consumes one complete synthetic snapshot of a booking and its settled payment transactions. The venture supplies the current state, due times, accountable operator, and delivery evidence. Reconciliation calculates the net collected and records each overdue obligation in a local SQLite inbox. An operator can run it directly from the checkout:

```sh
python3 automation/bookings/reconcile.py tests/fixtures/bookings/paid.json \
  --inbox /tmp/nix-booking-rehearsal.sqlite --at 2026-12-04T10:00:00Z
python3 -m unittest discover -s tests -p test_booking_rehearsal.py -v
```

The example returns 12000 minor units of ILS and one overdue assignment for the duty coordinator. Run it again with the same inbox to simulate a restart. The acceptance tests also exercise fulfillment, cancellation, partial and full refunds, duplicate payment notifications, and two ventures using the same booking reference.

## Source contract

Each invocation reads the latest complete snapshot. Serialize reads for each booking and use a fresh inbox for each independent rehearsal. The snapshot uses opaque venture and booking references, one currency, positive integer minor units and stable provider transaction IDs. An empty receipt list means the provider confirmed zero transactions. When a source is unavailable, skip reconciliation and retain the existing cases. Duplicate copies of a transaction must agree on amount and kind.

The venture supplies a deadline for each applicable step. A booked lesson needs assignment, an assigned lesson needs delivery, and a delivered lesson requires a source evidence reference. Underpayment remains open for collection, overpayment needs reconciliation, and a cancelled lesson with a positive balance needs a refund. Cases become active on the first reconciliation at or after the deadline. Reconciliation closes resolved cases and preserves the row across retries.

The exercise uses a simulated clock and local receipts. The inbox demonstrates durable routing. Payment-provider integration and live staff delivery remain follow-through work in [task 170](https://github.com/its-nix/os/issues/170).

## Scheduled local rehearsal and acknowledgement

From the checkout, run a poll, open the operator's inbox, then acknowledge the ID returned by the list command:

```sh
python3 -m automation.bookings.worker --inbox /tmp/nix-booking-rehearsal.sqlite poll tests/fixtures/bookings --at 2026-12-04T10:01:00Z
python3 -m automation.bookings.worker --inbox /tmp/nix-booking-rehearsal.sqlite list --owner duty-coordinator
python3 -m automation.bookings.worker --inbox /tmp/nix-booking-rehearsal.sqlite ack --owner duty-coordinator 1
```

The inbox is a local pull channel. Owner names select a queue on a trusted operator account. Acknowledgement records receipt and leaves the obligation open until the venture supplies evidence. Reassignment, a changed deadline or recurrence opens a fresh case ID. Compare the detected and due timestamps to measure downtime and polling latency.

The optional Linux user timer expects the checkout at `~/.local/share/nix-os`. Place one complete JSON snapshot per booking in `${XDG_STATE_HOME:-$HOME/.local/state}/nix-bookings/snapshots/` (create the directory first). Keep a stable filename for each booking, publish replacements by atomic rename, and retain terminal snapshots until reconciled. Missing files leave known cases open. Failed files are reported while other valid bookings continue. Use one poller per inbox and keep the standalone rehearsal CLI on its own database when the timer runs.

Copy both unit files into `~/.config/systemd/user/`, run `systemctl --user daemon-reload`, then `systemctl --user enable --now nix-bookings.timer`. The timer catches up on activation; unattended operation requires the user service manager to remain available. Stop it with `systemctl --user disable --now nix-bookings.timer`. No deployment installs these units automatically.
