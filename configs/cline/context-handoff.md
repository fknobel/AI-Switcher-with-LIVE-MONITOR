# Context Management & Task Handoff
Monitor the current context window usage. Whenever context usage reaches approximately 100,000 to 105,000 tokens during a code analysis, stop reading new files, summarize all findings, file paths, architectural insights, and remaining analysis steps in detail, and immediately use the `new_task` tool to hand over the continuation to a fresh task.
