"""LLM-based review sentiment, run as an independent background job.

Flow: a finished scrape job calls ``dispatch.enqueue(job_id)`` -> Celery task
``sentiment.process_job`` (queue ``sentiment``, its own worker) reads that
job's saved reviews/comments back from MongoDB, skips anything already
analysed, and classifies the rest with the configured LLM provider in batches.
Results go to ``review_llm_sentiments`` / ``product_sentiment_summaries``; job
progress to ``sentiment_jobs``. Scraped collections are only read.
"""

# Bump when the prompt or output format changes in a way that should
# re-classify existing results (part of every review's input_hash).
PROMPT_VERSION = "v1"

LABELS = ("positive", "negative", "neutral", "mixed", "unclassified")
ASPECT_LABELS = ("positive", "negative", "neutral")
