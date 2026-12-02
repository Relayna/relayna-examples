# Changelog

## Unreleased

### Added

- A standalone text-analysis demo that submits work over HTTP and steers it over WebSocket. The activity view shows durable receipts, applied or rejected feedback, and the finalization cutoff.
- A verifier that restarts the API and interrupts a worker, then checks lease recovery, receipt replay, and the updated result.

### Dependencies

- The demo pins the Relayna SDK 1.15.0 and Spooltail 0.0.7 source revisions.
