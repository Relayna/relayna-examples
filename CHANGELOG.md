# Relayna Examples changelog

## 0.1.0 - 2026-12-17

First versioned collection of the standalone examples. The original text worker retains its pinned dependencies.

- [Translate and summarize](interactive/README.md) with clarification, approval, live edits, cancellation and restart recovery. Compare snapshots and restore all or part of a draft.
- Search a fixture, filter duplicate sources and pass reviewed text to another service. Use the [REST adapter](interactive/ADAPTER.md) to integrate a service without a model.
- Use the [portable worker guide](docs/portable-services.md) to run a standard report, approval-only review and four conversational workers on either Spooltail or RabbitMQ with Redis. Backend selection is per service.
