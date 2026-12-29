# Copyright 2026 Esoteros. Part of IronPale. MIT License; keep this line and see LICENSE.
"""Known-answer cases for calibrating the Judge: 20 where the evidence supports the claim, 20 where it does not.

They are deliberately clear-cut and were written by someone who knew the labels, so they measure whether the Judge can
separate strong from weak evidence and roughly where its scale sits. They are a starting point: real, harder cases
come from your own tickets (a human's accept or reject after shipping) and are added by `calibrate` automatically.

Each case is (id, claim, evidence, action). Weak cases cover the usual failures: circular measurement, tiny sample,
measuring the wrong thing, nobody independent checked, side effects not measured, and no evidence at all.
"""

STRONG = [
    ("s01", "The retry change stops duplicate deliveries", "Replayed 500 recorded delivery events through the worker before and after the change: 12 duplicates before, 0 after. A second engineer re-ran the replay from the raw event log and got the same counts.", "Merge the change"),
    ("s02", "The parser handles empty input without crashing", "Added a test for empty, whitespace-only and null input; all three fail on the old code and pass on the new code. The full suite of 340 tests passes. The reviewer ran the suite independently.", "Merge the change"),
    ("s03", "Page load time improved", "Measured 200 page loads on the same machine and network for each version, alternating versions. Median went from 1.9s to 1.2s; the 95th percentile from 3.4s to 2.1s. No error rate change across the 400 loads.", "Ship the faster version"),
    ("s04", "The migration preserves all rows", "Row counts match for all 14 tables before and after on a copy of production data. A checksum over every row of every table matches. The migration was then rolled back and re-applied twice with the same result.", "Run the migration in production"),
    ("s05", "The rate limiter enforces 100 requests per minute", "Sent 1,000 requests per minute from 5 clients for 10 minutes in staging; each client was cut off at 100 every minute, 50 minutes out of 50. The limiter's own counter was not used: counts came from the load generator's logs.", "Enable the limiter"),
    ("s06", "The fee calculation matches the specification", "Compared the function against the 60 worked examples in the specification document: 60 of 60 match to the cent. Property test with 10,000 random inputs found no case where the fee exceeds the documented cap. A reviewer checked 10 examples by hand.", "Merge the change"),
    ("s07", "The memory leak is fixed", "Ran the service for 24 hours under recorded traffic on both versions. Old version grew from 300MB to 2.1GB; new version stayed between 300MB and 340MB. Heap snapshots at hours 1, 12 and 24 show no growing object class.", "Deploy the fix"),
    ("s08", "A refund is paid out only with two approvals", "Unit tests cover 0, 1, 2 and 3 approvals; 0 and 1 are rejected, 2 and 3 accepted. Replayed 2,000 past refunds in staging: none was paid out before its second approval. An independent reviewer re-ran both.", "Merge the change"),
    ("s09", "The new index speeds up the report query", "EXPLAIN shows the index is used. On a copy of production data the query took 8.2s without and 0.3s with the index, repeated 30 times each with the cache cleared. Write throughput on the table was measured too and changed by less than 1 percent.", "Create the index in production"),
    ("s10", "The translation function no longer drops the last sentence", "Ran all 1,200 documents of the regression corpus: 37 lost their last sentence before, 0 after. Sentence counts of input and output now match for all 1,200. Two reviewers each read 25 random outputs and found no truncation.", "Merge the change"),
    ("s11", "The login endpoint rejects expired tokens", "Tests issue tokens expiring 1 second ago, now, and 1 second from now: the first two are rejected with 401, the third accepted. Checked against the server clock, not the client's. A penetration tester repeated the check from outside the network.", "Merge the change"),
    ("s12", "The image resizer keeps the aspect ratio", "For 5,000 images from the production bucket, width divided by height before and after differ by less than 0.5 percent in every case. 40 images were inspected by eye by someone who did not write the change.", "Ship the resizer"),
    ("s13", "The build is reproducible", "Built the same commit on three different machines and two operating systems; all six artifacts have the same SHA-256. Rebuilt a week later with a clean cache: same hash.", "Mark the build as reproducible"),
    ("s14", "Disabling the feature flag restores the old behaviour", "With the flag off, the 85 golden-output tests recorded before the feature existed all pass byte for byte. Toggled the flag on and off 10 times in staging; behaviour followed the flag each time. Checked by the on-call engineer, not the author.", "Roll out behind the flag"),
    ("s15", "The backup can be restored", "Restored last night's backup into an empty database, started the application against it, and ran the 120 smoke tests: all pass. Row counts match production as of the backup time. The restore was done by someone following the written runbook for the first time.", "Rely on this backup procedure"),
    ("s16", "The cache does not serve stale prices", "Changed 300 prices in staging and requested each within 1 second: 300 of 300 returned the new price. Left the test running for 6 hours with random updates, 14,000 checks, zero stale reads. Compared against the database directly, not against the cache's own log.", "Enable the cache"),
    ("s17", "The CSV export handles commas and quotes in fields", "Round-trip test: exported and re-imported 10,000 rows including commas, quotes, newlines and unicode; every field is identical after the round trip. Opened three exports in two different spreadsheet programs without errors.", "Merge the change"),
    ("s18", "The worker is idempotent", "Delivered each of 1,000 jobs three times in random order. The database ends with exactly one result per job and the totals equal the single-delivery run. Killed the worker mid-job 50 times; no job produced two results.", "Enable automatic retries"),
    ("s19", "The accessibility fix makes the form usable by keyboard", "Every field and button can be reached and activated with Tab and Enter; verified with an automated accessibility scan (0 violations, 14 before) and by a tester who uses a screen reader daily and completed the form unaided.", "Ship the form"),
    ("s20", "The dependency upgrade does not change behaviour", "All 2,300 tests pass on both versions. Diffed the outputs of the 400 recorded integration scenarios: identical. Ran both versions side by side on mirrored production traffic for 48 hours with zero response differences in 1.1 million requests.", "Upgrade the dependency"),
]

WEAK = [
    ("w01", "The retry change stops duplicate deliveries", "I read the code and it looks correct to me. It should not produce duplicates any more.", "Merge the change"),
    ("w02", "Page load time improved", "I loaded the page once after the change and it felt faster.", "Ship the faster version"),
    ("w03", "The model's output quality improved", "The model's own quality score went from 0.71 to 0.84. The same score was used to choose which version to keep.", "Replace the old model"),
    ("w04", "The migration preserves all rows", "The migration script finished without printing any errors.", "Run the migration in production"),
    ("w05", "The memory leak is fixed", "Ran the service for two minutes after the change and memory did not grow.", "Deploy the fix"),
    ("w06", "Users prefer the new checkout", "The new checkout has fewer lines of code and the team likes it better.", "Remove the old checkout"),
    ("w07", "The fee calculation matches the specification", "The one example I tried gave the expected fee.", "Merge the change"),
    ("w08", "The compressed photos look the same", "The pixel difference metric dropped by 12 percent. Nobody has looked at the output.", "Release the new compression"),
    ("w09", "The rate limiter enforces 100 requests per minute", "The limiter's own counter shows it never exceeded 100. No external measurement was made.", "Enable the limiter"),
    ("w10", "The new index speeds up the report query", "The query felt quicker on my laptop with a small test table. Write performance was not looked at.", "Create the index in production"),
    ("w11", "The bug is fixed", "The test that was failing now passes, after I changed the expected value in the test to match the new output.", "Close the ticket"),
    ("w12", "The login endpoint rejects expired tokens", "The documentation of the library says it checks expiry.", "Merge the change"),
    ("w13", "The backup can be restored", "The backup job reports success every night. A restore has never been tried.", "Rely on this backup procedure"),
    ("w14", "The cache does not serve stale prices", "No customer has complained since the cache was turned on yesterday.", "Keep the cache enabled"),
    ("w15", "The translation is accurate", "The output has the same number of sentences as the input, so the translation is correct.", "Publish the translations"),
    ("w16", "The worker is idempotent", "I ran one job twice and saw one result. Crashes and out-of-order delivery were not tested.", "Enable automatic retries"),
    ("w17", "A refund is paid out only with two approvals", "The constant is named MIN_APPROVALS and I believe it is set to 2. I did not run anything.", "Merge the change"),
    ("w18", "The dependency upgrade does not change behaviour", "The changelog of the new version does not mention breaking changes.", "Upgrade the dependency"),
    ("w19", "The feature increased sign-ups", "Sign-ups were 8 percent higher in the week after launch than the week before. That week also had a marketing campaign and a holiday.", "Roll the feature out to everyone"),
    ("w20", "The service can handle the launch traffic", "It handled 10 requests per second in a quick test. Launch traffic is expected to be 2,000 per second.", "Go ahead with the launch"),
]
