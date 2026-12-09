# Context Window Safety Handoff

When conversation context reaches ~100,000 tokens (limit: 105,000), summarize progress and use `new_task` to continue cleanly without context overflow.
