# Viva note 5 - Scheduler replay checks (Experiment 6)

**Question.** Offline, on logged answers, can we say anything about the schedule REMEM would recommend? Two honest checks:
1. **Calibration at recommended times.** For each logged review, compute the recommended gap at the 85% target from the state before it. Group reviews by actual gap / recommended gap. If the predicted chance of a correct answer matches what happened for reviews near the recommendation, the predictions the schedule relies on can be trusted.
2. **Target sweep.** For targets 0.75 to 0.95: the recommended gaps, how many are clipped by the 1-day and 180-day limits, the implied reviews per concept-month, and how many real reviews fell near the recommendation.

**What it is not.** It is not evidence that following the schedule helps learning. Everything is judged by REMEM's own model, so it is circular for that question. That claim rests on SimLab (known truth) and the live pilot.

**Results.** The EdNet-fitted curve (beta 0.022) is almost flat: it recommends the 180-day maximum for most targets, so it cannot schedule. The deployed starter prior recommends gaps of days to weeks (median 19 days at 85%; 1.2 reviews per concept-month at 0.75 up to 8.3 at 0.95). Near the recommendation its predictions are not well calibrated (calibration error 0.067 within 0.5x to 2x; threshold 0.05): too optimistic for early reviews, too pessimistic for very late ones. So the recommendations are flagged unreliable on EdNet.

**Things to say if asked.**
- *The verdict rule changed?* Yes, and it is disclosed: it was first written on the narrow "on time" band (0.8-1.25x), where the prior passes (ECE 0.042); it was widened to 0.5-2x for more reviews, where it fails (0.067). Both are reported; the wider band is the verdict.
- *Why does the app still use the prior?* The fitted curve is unusable; the prior is a documented starting point (D15) and the pilot measures its calibration on real study notes.
- *Is EdNet the right test?* It is English test practice, not study notes, so a poor result there is a warning, not a verdict on the pilot.


---

## Addendum: live pilot (Experiment 11), "why did your method not win?"

**Pilot numbers (live snapshot, 13 Dec 2026).** 13 students completed the Remem Test (a 14th, user04, did one day of activity and dropped out; counted as attrition). About 107 concepts, each randomly assigned REMEM, SM-2 or fixed 3-day at creation, balanced within student, hidden from the student.

| | REMEM | SM-2 | Fixed 3-day |
|---|---|---|---|
| Remem Test score (mean of student means) | 55% | 56% | 67% |
| Reviews per concept | 6.9 | 8.9 | 10.7 |
| Mean gap between reviews | 7.2 d | 4.8 d | 4.5 d |

Paired by student: REMEM below fixed in 10 of 13 (mean -12 points; unadjusted Wilcoxon p about 0.02); against SM-2 a tie (5 wins, 7 losses, p about 0.95). Regular users only (5+ active days, chosen by activity, not by score): same picture (-11.6 points). Calibration of predicted recall was optimistic: predicted 0.94 vs 0.68 observed in the top bin, 0.85 vs 0.56 in the next.

### The answer in four sentences
1. In this pilot, REMEM did not beat a fixed 3-day schedule on delayed recall, and I report that as the result.
2. It scheduled fewer reviews with longer gaps, and its predicted recall was too optimistic at those gaps (the overconfidence at 4+ day gaps I had already flagged, which is why the model was frozen and not tuned mid-pilot).
3. So the pilot did what it was designed to do: test the model on real study notes, and it found a specific, measurable weakness.
4. No claim is made that REMEM improves learning; the scheduler's case rests on three angles, and this one is the weakest-supporting but most realistic.

### Likely questions
- **Is your method simply worse?** On delayed recall at this sample, it was worse than fixed 3-day and equal to SM-2. It is cheaper in reviews, so it is a trade-off: fewer reviews, lower recall. A fixed schedule that reviews 55% more will usually retain more; the fair question is recall per review, and with n=13 I do not claim an answer on that.
- **Is the difference significant?** Not claimed. Spec section 16: pilot is descriptive and per-student paired only. The p of 0.02 is unadjusted and from 13 students; treat it as consistent, not proven.
- **Why not fix the model during the pilot?** Changing it mid-pilot would mix versions in one analysis. It was frozen on purpose; a refit is offline afterwards.
- **What is the fix?** Refit beta and w on pilot reviews (a labelled secondary analysis, FR in spec 17), or cap intervals (for example at 3-4 days) until calibration holds. Either must be re-tested; I do not claim it works.
- **Why did the EdNet results look better?** Different content and gaps: EdNet is English test practice with mostly short gaps; the fitted curve was nearly flat and could not schedule at all (note 5). The pilot is the first test on real notes, and it agrees with note 5's warning that the prior is too optimistic at long gaps.
- **Did you pick students to make it look better?** No. Main result is all 13 completers. A check on regular users (5+ active days, rule set by activity not score) gives the same direction. Dropping students did not help, which is why I report the full sample.
- **What about the student who dropped out?** user04 gave one day of data and left; counted as attrition, not as a participant in the Remem Test.
- **Students were irregular. Does that invalidate it?** It is a limitation and a finding: 59% of tracked reviews were overdue, median 2.4 days late. Real learners are late, which hurts long-interval schedules most. It does not invalidate the arm comparison, since every arm is affected within the same student.
- **Where does REMEM still earn its place?** SimLab: about 47% fewer reviews than SM-2 at matched coverage and a tie with the best tuned fixed interval (exp10). Calibration and BKT layers work on EdNet. The deployed, explained scheduler is a complete pipeline.
- **What would you do with another month?** Refit on pilot data, cap intervals, run a second pilot with the corrected model and more students.

### Limits to state unprompted
n=13, self-selected, one attrition, irregular usage, LLM-written questions, three Remem Test questions per concept, no significance claim, no claim of learning benefit.
