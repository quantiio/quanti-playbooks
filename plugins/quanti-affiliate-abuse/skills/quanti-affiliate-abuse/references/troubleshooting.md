# Affiliate audit — known pitfalls

1. **Quanti tag outside the semantic layer.** `get_schema_context` may return nothing for
   the tag's dataset, and `INFORMATION_SCHEMA` is refused by `execute_query`. Query
   `raw_hits` directly, after a `dry_run`.
2. **Duplicate conversions in the tag.** Some sites send each purchase twice, once with a
   `test_` conversion type. The generator counts distinct order ids and drops `test_*`
   types: tell the user it does.
3. **Tag consent unusable.** Consent fields may be empty or hold only a consent tool
   version number. Take consent from the GA4 export (`privacy_info`), or say it cannot be
   checked.
4. **Time zones.** The tag's `datetime` and GA4's `event_timestamp` are in UTC; Kwanko's
   `completed_at` is in local time. Never compare raw hours across sources; the seconds
   since the last affiliate click are computed on the network side only.
5. **Unstable customer id.** It may be created at each checkout and coexist with another
   id format. That is what makes "several customer ids per device" a strong signal, but
   never use it as a person's identity.
6. **GA4 export.** No modelled data. Events without `user_pseudo_id` are cookieless pings
   (analytics consent refused): the generator excludes them.
7. **Kwanko.** The `date` column may be empty: the generator uses `completed_at`.
   Commission = `spending_value`. One transaction can credit several publishers (one row
   each): the generator sums them per order. Validation looks monthly: early in a month,
   the previous month moves to approved.
8. **"Approved" is not "paid".** Payment shows on the network's invoices only.
9. **Cost.** 10 GiB billed per query by default. A year of GA4 purchase events or of tag
   hits can be several GiB: always `dry_run` first, start with 3 months if needed, raise
   `max_bytes_billed` only with the user's agreement.
10. **False positives.** Support, store or call-centre devices (many orders, different
    accounts, often varied paid products), families (2-3 accounts), B2B fleets. The
    value cap and, with GA4, the affiliate source rule remove most of them: the user
    validates the list at step 5.
11. **Low match rate.** Compare the samples of `match` and `network-sample`: a prefix
    (`CMD-`), suffix or case difference is fixed with `order_key_regex`. If the formats
    are the same, the suspect orders simply did not go through affiliation.
12. **`create_aggregation_view` refused.** 20 objects already in `quanti_agg`: the user
    removes an unused one first. A name already taken: the daily check already exists,
    show it with `list_aggregation_views`.
