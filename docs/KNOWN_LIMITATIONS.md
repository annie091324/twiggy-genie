# Known limitations

What Twiggy Genie does not do, or does only partly. Each item says why, and what would fix it.

## Product and data

- **ETA uses straight-line distance.** Travel time is the haversine distance × 1.3 (a road factor) at
  25 km/h plus a 3-minute pickup buffer. There's no road network or traffic. A maps API would fix it.
- **Delivery is simulated.** Orders move one stage every 20 seconds, so a full delivery takes about
  80 seconds. That keeps demos short; it isn't a real dispatch system.
- **The delivery location is the city centre** unless the profile has coordinates. Addresses are free
  text and aren't geocoded.
- **Allergen and diet data are the dataset's own labels.** Genie trusts the `allergens`, `veg_type` and
  `jain_friendly` fields. Cross-contamination is unknown, and there are no ingredient lists, so there is
  no ingredient-level check (for example for Sattvik or fasting diets).
- **Prices never change in the dataset,** so there is no price-drift check between preview and order.
  Any change to the cart's contents, quantities or total voids the confirmation anyway.
- **GST is shown as included in menu prices** (5%), and delivery is free. There are no surge fees.

## Safety and auth

- **A server can't prove a human said yes to a third-party assistant.** `place_order` needs a
  confirmation id that only `preview_order` produces, and the exact amount re-confirmed above ₹2,000 or
  above the budget. Whether the user really saw the preview is up to the client. Genie enforces it in
  its own gate.
- **Bearer tokens, not OAuth.** Tokens are random, stored only as SHA-256 hashes, expire, and can be
  revoked, but hosted assistants can't connect in one click.
- **The injection filter is pattern-based.** It catches all 8 injected descriptions in the dataset, and
  restaurant text is treated as data in any case: injected text can't add items, skip confirmation or
  change the address. New phrasings might still get through the filter itself.

## Agent and evals

- **Free-tier LLM limits.** Groq's free tier allows 100 requests per model per day and 8,000 tokens per
  minute. When it runs out, Genie switches to its offline planner and shows a notice. The live demo may
  be on the planner.
- **The planner was built against the sample intents.** Its 40/40 is a best case; new phrasings do less
  well. The LLM handles those better but costs quota.
- **The LLM evals are split across two models and two days** for the same quota reason. See the
  [evaluation report](EVALUATION_REPORT.md).
- **Weather suggestions may fall back to time of day.** Open-Meteo didn't respond from the Render
  server when checked, so the live site may show time-of-day suggestions only.

## Hosting

- **Render's free tier sleeps after 15 minutes idle.** A GitHub Action pings `/healthz` every 5 minutes
  to prevent it. GitHub can delay scheduled runs, so a cold start of 30–60 seconds is still possible.
- **One web instance.** Writes go through a process lock, which keeps them atomic but limits
  throughput. Several instances would need row-level locking in Postgres.
