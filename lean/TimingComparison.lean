import Receipt

/-! Soundness of elapsed-time rewards on a preissued campaign. All times use a common
tick unit. Candidate observations come from the existing controller. Reference observations
come from a separate authority before the candidate runs. See the README for the runtime
obligations of both authorities. -/

namespace TimingComparison
open Receipt

variable {α : Type}

abbrev Score (α : Type) := List Nat → List Measurement → α

/-- Giving more credit for the reference or reducing a candidate's charge can only help
when inputs, replies and correctness agree. -/
def ComparisonMonotone [LE α] (score : Score α) : Prop :=
  ∀ {bs ds ms is}, Pointwise (· ≤ ·) bs ds → Pointwise Measurement.Covers ms is →
    score bs ms ≤ score ds is

theorem deadline_monotone (budget : Nat) :
    ComparisonMonotone (fun _ => allPass budget) :=
  fun _ hc => allPass_antitone budget _ _ hc

private theorem reference_products {bs ds : List Nat} (h : Pointwise (· ≤ ·) bs ds) :
    bs.length = ds.length ∧ (bs.all (0 < ·) → ds.all (0 < ·)) ∧
      bs.foldr (· * ·) 1 ≤ ds.foldr (· * ·) 1 := by
  induction h with
  | nil => simp
  | cons h _ ih =>
    refine ⟨by simp [ih.1], ?_, Nat.mul_le_mul h ih.2.2⟩
    simp only [List.all_cons, Bool.and_eq_true, decide_eq_true_eq]
    exact fun ⟨hp, hs⟩ => ⟨Nat.lt_of_lt_of_le hp h, ih.2.1 hs⟩

theorem geometric_monotone (p q : Nat) : ComparisonMonotone (geoPass p q) := by
  intro bs ds ms is hb hc
  apply Nat.le_trans (geoPass_antitone p q bs ms is hc)
  obtain ⟨hl, hp, hprod⟩ := reference_products hb
  unfold geoPass
  split
  · rename_i h
    obtain ⟨hne, hlen, hpos, hbs, hok, hcost⟩ := h
    rw [ite_eq_left ⟨hne, hlen.trans hl, hpos, hp hbs, hok,
      Nat.le_trans hcost (Nat.mul_le_mul_left _ hprod)⟩]
    exact Nat.le_refl _
  · exact Nat.zero_le _

/-- One fixed number in the policy, or two clock samples taken inside a clean reference
call together with its actual reply. Reference credit is committed per nonce. -/
inductive Baseline
  | published (ticks : Nat)
  | measured (first last : Nat) (reply : Bytes)
  deriving DecidableEq, Repr

inductive ReferenceMode | published | measured
  deriving DecidableEq, Repr

def ReferenceMode.allows : ReferenceMode → Baseline → Bool
  | .published, .published _ | .measured, .measured .. => true
  | _, _ => false

structure Slot where
  nonce : Bytes
  baseline : Baseline
  deriving DecidableEq, Repr

structure Manifest where
  campaign : Bytes
  policy : Policy
  checkerVersion : Bytes
  ruleId : Bytes
  referenceMode : ReferenceMode
  candidateArtifact : Bytes
  candidateClock : Bytes
  referenceArtifact : Bytes
  referenceClock : Bytes
  referenceAllowance : Nat
  slots : List Slot
  deriving DecidableEq, Repr

/-- The grader implementation and its registered names come from the verifier. -/
structure Grader (α : Type) where
  taskId : Bytes
  checkerVersion : Bytes
  ruleId : Bytes
  referenceMode : ReferenceMode
  task : Task
  score : Policy → Score α

def Manifest.attempts (m : Manifest) : List Attempt :=
  m.slots.map fun s => ⟨s.nonce, m.candidateArtifact, m.candidateClock⟩

def Slot.credit (T : Task) (ε : Nat) (s : Slot) : Option Nat :=
  match s.baseline with
  | .published ticks => some ticks
  | .measured first last reply =>
    if first ≤ last ∧ frame reply ∧ T.correct (T.gen s.nonce) reply then
      some (last - first - 2 * ε)
    else none

structure Bundle where
  manifest : Manifest
  records : List (List Obs)
  deriving DecidableEq, Repr

/-- Pure scoring entry point. The caller supplies the expected manifest independently
and authenticates the bundle in that context. A rejected bundle yields no certificate. -/
def certify (g : Grader α) (expected : Manifest) (b : Bundle) : Option α := do
  guard (b.manifest = expected ∧ expected.policy.task = g.taskId ∧
    expected.checkerVersion = g.checkerVersion ∧ expected.ruleId = g.ruleId ∧
    expected.referenceMode = g.referenceMode ∧
    expected.slots.all (fun s => g.referenceMode.allows s.baseline) ∧ expected.slots ≠ [])
  let credits ← expected.slots.mapM (Slot.credit g.task expected.referenceAllowance)
  let ms ← checkAll g.task expected.policy expected.attempts b.records
  pure (g.score expected.policy credits ms)

def reward (noPay : α) (g : Grader α) (expected : Manifest) (b : Bundle) : α :=
  (certify g expected b).getD noPay

private theorem checked {g : Grader α} {m : Manifest} {b : Bundle} {n : α}
    (h : certify g m b = some n) :
    (b.manifest = m ∧ m.policy.task = g.taskId ∧ m.checkerVersion = g.checkerVersion ∧
      m.ruleId = g.ruleId ∧ m.referenceMode = g.referenceMode ∧
      m.slots.all (fun s => g.referenceMode.allows s.baseline) ∧ m.slots ≠ []) ∧
    ∃ bs ms, m.slots.mapM (Slot.credit g.task m.referenceAllowance) = some bs ∧
      checkAll g.task m.policy m.attempts b.records = some ms ∧
      g.score m.policy bs ms = n := by
  unfold certify at h
  simp only [guard, Option.bind_eq_bind, Option.bind_eq_some_iff, Option.pure_def,
    Option.some.injEq] at h
  split at h
  · rename_i binds
    obtain ⟨_, _, bs, hb, ms, hm, hn⟩ := h
    exact ⟨binds, bs, ms, hb, hm, hn⟩
  · simp at h

/-- A grader registered for physical comparisons accepts measured observations in every
slot. A grader registered for published comparisons accepts only published credits. -/
theorem binds_reference_mode {g : Grader α} {m : Manifest} {b : Bundle} {n : α}
    (h : certify g m b = some n) :
    m.referenceMode = g.referenceMode ∧ ∀ s ∈ m.slots, g.referenceMode.allows s.baseline = true := by
  obtain ⟨⟨_, _, _, _, hm, hs, _⟩, _⟩ := checked h
  exact ⟨hm, List.all_eq_true.mp hs⟩

/-- A record accepted in a given position belongs to the issued nonce in that position. -/
private theorem checked_nonce {T : Task} {π : Policy} {a : Attempt} {os : List Obs}
    {x : Measurement} (h : check T π a os = some x) : os.head? = some (.issue a.nonce) := by
  unfold check at h
  split at h
  · split at h
    · rename_i good
      simp [good.1]
    · cases h
  · cases h

/-- A certified campaign used exactly the scheduled attempts. The per-attempt checker
also matches issue nonce, artifact, input and clock inside every accepted record. -/
theorem binds_campaign {g : Grader α} {m : Manifest} {b : Bundle} {n : α}
    (h : certify g m b = some n) :
    b.manifest = m ∧ m.slots ≠ [] ∧ (m.slots.map Slot.nonce).Nodup ∧
      b.records.map List.head? = m.slots.map (fun s => some (Obs.issue s.nonce)) := by
  obtain ⟨⟨hb, _, _, _, _, _, hne⟩, _, ms, _, hc, _⟩ := checked h
  unfold checkAll at hc
  split at hc
  · rename_i hnd
    have ordered {as : List Attempt} {logs : List (List Obs)} {xs : List Measurement}
        (he : checkEach g.task m.policy as logs = some xs) :
        logs.map List.head? = as.map (fun a => some (Obs.issue a.nonce)) := by
      induction as generalizing logs xs with
      | nil => cases logs <;> simp_all [checkEach]
      | cons a as ih =>
        cases logs with
        | nil => simp [checkEach] at he
        | cons o os =>
          simp only [checkEach, Option.bind_eq_bind, Option.bind_eq_some_iff,
            Option.pure_def, Option.some.injEq] at he
          obtain ⟨_, hu, _, hs, _⟩ := he
          simp [checked_nonce hu, ih hs]
    exact ⟨hb, hne, by simpa [Manifest.attempts, List.map_map, Function.comp_def] using hnd,
      by simpa [Manifest.attempts, List.map_map, Function.comp_def] using ordered hc⟩
  · cases hc

/-- Authenticated candidate records and the primitive assumptions of the single-run proof.
The equality refers to the actual worlds of the issued campaign, in ledger order. -/
structure CandidateOrigin (g : Grader α) (m : Manifest) (b : Bundle) (ws : List World) : Prop where
  records : b.records = ws.map World.obs
  reachable : ∀ w ∈ ws, Reachable g.task w
  clocks : Pointwise (fun a w => ClockLaw a.clock m.policy.allowance w) m.attempts ws

private theorem checked_candidates {g : Grader α} {m : Manifest} {b : Bundle} {ws : List World}
    {ms : List Measurement} (o : CandidateOrigin g m b ws)
    (hc : checkAll g.task m.policy m.attempts b.records = some ms) :
    ∃ is, ws.mapM (ideal g.task) = some is ∧ Pointwise Measurement.Covers ms is := by
  rw [o.records] at hc
  unfold checkAll at hc
  split at hc
  · exact checkEach_covers o.reachable hc o.clocks
  · cases hc

private theorem refs_refl (bs : List Nat) : Pointwise (· ≤ ·) bs bs := by
  induction bs with
  | nil => exact .nil
  | cons _ _ ih => exact .cons (Nat.le_refl _) ih

/-- Policy comparison: reference credit is exactly what this issuer committed.
The ideal candidate costs are derived from the world's disclosure and delivery events. -/
theorem committed_score_sound [LE α] {g : Grader α} {m : Manifest} {b : Bundle} {ws : List World}
    {n : α} (mono : ComparisonMonotone (g.score m.policy))
    (origin : CandidateOrigin g m b ws) (h : certify g m b = some n) :
    ∃ bs is, m.slots.mapM (Slot.credit g.task m.referenceAllowance) = some bs ∧
      ws.mapM (ideal g.task) = some is ∧ n ≤ g.score m.policy bs is := by
  obtain ⟨_, bs, _, hb, hc, rfl⟩ := checked h
  obtain ⟨is, hi, hcov⟩ := checked_candidates origin hc
  exact ⟨bs, is, hb, hi, mono (refs_refl _) hcov⟩

/-- For a deadline there is no reference-clock premise. Every paid answer was correct
and its actual elapsed time was within the published budget. -/
theorem deadline_pass_sound {g : Grader Nat} {m : Manifest} {b : Bundle} {ws : List World}
    (rule : g.score m.policy = fun _ => allPass m.policy.budget)
    (origin : CandidateOrigin g m b ws) (paid : certify g m b = some 1) :
    ∃ is, ws.mapM (ideal g.task) = some is ∧ is ≠ [] ∧
      is.all (fun i => i.correct && decide (i.charge ≤ m.policy.budget)) := by
  have mono : ComparisonMonotone (g.score m.policy) := rule ▸ deadline_monotone _
  obtain ⟨_, is, _, hi, le⟩ := committed_score_sound mono origin paid
  rw [rule] at le
  simp only [allPass] at le
  split at le
  · exact ⟨is, hi, by assumption⟩
  · contradiction

/-- The reference monitor observes a call independently of the candidate. True event
instants and sampled readings are separate quantities. -/
structure Sample where
  instant : Nat
  reading : Nat
  deriving Repr

structure ReferenceRun where
  campaign : Bytes
  artifact : Bytes
  clock : Bytes
  nonce : Bytes
  input : Bytes
  reply : Bytes
  began : Nat
  first : Sample
  last : Sample
  ended : Nat
  deriving Repr

def ReferenceRun.elapsed (r : ReferenceRun) : Nat := r.ended - r.began

def Sample.Within (s : Sample) (ε : Nat) : Prop :=
  s.reading ≤ s.instant + ε ∧ s.instant ≤ s.reading + ε

/-- Primitive provenance, clock and event-placement obligations for the independent,
protected reference execution. Each slot must actually have measured evidence. -/
structure ReferenceOrigin (T : Task) (m : Manifest) (s : Slot) (r : ReferenceRun) : Prop where
  campaign : r.campaign = m.campaign
  artifact : r.artifact = m.referenceArtifact
  clock : r.clock = m.referenceClock
  nonce : r.nonce = s.nonce
  input : r.input = T.gen s.nonce
  observed : s.baseline = .measured r.first.reading r.last.reading r.reply
  inside : r.began ≤ r.first.instant ∧ r.first.instant ≤ r.last.instant ∧ r.last.instant ≤ r.ended
  firstClock : r.first.Within m.referenceAllowance
  lastClock : r.last.Within m.referenceAllowance

theorem reference_credit_sound {T : Task} {m : Manifest} {s : Slot} {r : ReferenceRun} {v : Nat}
    (o : ReferenceOrigin T m s r) (h : s.credit T m.referenceAllowance = some v) :
    T.correct r.input r.reply = true ∧ v ≤ r.elapsed := by
  simp only [Slot.credit, o.observed] at h
  split at h
  · rename_i hgood
    cases h
    refine ⟨o.input ▸ hgood.2.2, ?_⟩
    obtain ⟨hstart, _, hend⟩ := o.inside
    have ha := o.firstClock.2
    have hb := o.lastClock.1
    unfold ReferenceRun.elapsed
    omega
  · cases h

private theorem reference_credits {T : Task} {m : Manifest} {ss : List Slot}
    {rs : List ReferenceRun} {bs : List Nat} (os : Pointwise (ReferenceOrigin T m) ss rs)
    (h : ss.mapM (Slot.credit T m.referenceAllowance) = some bs) :
    Pointwise (· ≤ ·) bs (rs.map ReferenceRun.elapsed) := by
  induction os generalizing bs with
  | nil => cases h; exact .nil
  | cons o _ ih =>
    simp only [List.mapM_cons, Option.bind_eq_bind, Option.bind_eq_some_iff, Option.pure_def,
      Option.some.injEq] at h
    obtain ⟨_, hv, _, ht, rfl⟩ := h
    exact .cons (reference_credit_sound o hv).2 (ih ht)

/-- Physical comparison: any accepted score is bounded by the score evaluated at the
actual costs of both sets of executions, for the same instances and candidate answers. -/
theorem measured_score_sound [LE α] {g : Grader α} {m : Manifest} {b : Bundle} {ws : List World}
    {rs : List ReferenceRun} {n : α} (mono : ComparisonMonotone (g.score m.policy))
    (origin : CandidateOrigin g m b ws)
    (refs : Pointwise (ReferenceOrigin g.task m) m.slots rs) (h : certify g m b = some n) :
    ∃ is, ws.mapM (ideal g.task) = some is ∧ n ≤ g.score m.policy (rs.map ReferenceRun.elapsed) is := by
  obtain ⟨_, _, _, hb, hc, rfl⟩ := checked h
  obtain ⟨is, hi, hcov⟩ := checked_candidates origin hc
  exact ⟨is, hi, mono (reference_credits refs hb) hcov⟩

/-- A paid geometric comparison implies the exact speed inequality on physical elapsed
times. Case costs below one tick count as one tick, as in the scoring rule. -/
theorem geometric_pass_sound {p q : Nat} {g : Grader Nat} {m : Manifest} {b : Bundle}
    {ws : List World} {rs : List ReferenceRun} (rule : g.score m.policy = geoPass p q)
    (origin : CandidateOrigin g m b ws) (refs : Pointwise (ReferenceOrigin g.task m) m.slots rs)
    (paid : certify g m b = some 1) :
    ∃ is, ws.mapM (ideal g.task) = some is ∧ is ≠ [] ∧ is.all (·.correct) ∧
      p ^ is.length * chargeProd is ≤ q ^ is.length * (rs.map ReferenceRun.elapsed).foldr (· * ·) 1 := by
  have mono : ComparisonMonotone (g.score m.policy) := rule ▸ geometric_monotone p q
  obtain ⟨is, hi, le⟩ := measured_score_sound mono origin refs paid
  rw [rule] at le
  unfold geoPass at le
  split at le
  · rename_i h
    exact ⟨is, hi, h.1, h.2.2.2.2⟩
  · contradiction

private theorem matching_lengths {β γ : Type} {R : β → γ → Prop} {xs : List β} {ys : List γ}
    (h : Pointwise R xs ys) : xs.length = ys.length := by
  induction h with
  | nil => rfl
  | cons _ _ ih => simp [ih]

/-- A missing or incomplete execution receives the designated minimum payout. This version covers rejected,
malformed and absent submissions as well as successful certificates. -/
def idealReward (noPay : α) (g : Grader α) (m : Manifest) (rs : List ReferenceRun) (ws : List World) : α :=
  if m.slots ≠ [] ∧ rs.length = m.slots.length ∧ ws.length = m.slots.length then
    ((ws.mapM (ideal g.task)).map (g.score m.policy (rs.map ReferenceRun.elapsed))).getD noPay
  else noPay

theorem reward_le_ideal [LE α] (noPay : α) (floor : ∀ x, noPay ≤ x) {g : Grader α} {m : Manifest} {b : Bundle} {ws : List World}
    {rs : List ReferenceRun} (mono : ComparisonMonotone (g.score m.policy))
    (origin : CandidateOrigin g m b ws)
    (refs : Pointwise (ReferenceOrigin g.task m) m.slots rs) :
    reward noPay g m b ≤ idealReward noPay g m rs ws := by
  cases h : certify g m b with
  | none => simpa [reward, h] using floor (idealReward noPay g m rs ws)
  | some n =>
    obtain ⟨_, hi, hle⟩ := measured_score_sound mono origin refs h
    have nonempty := (binds_campaign h).2.1
    have hr := (matching_lengths refs).symm
    have hw : ws.length = m.slots.length := by
      simpa [Manifest.attempts] using (matching_lengths origin.clocks).symm
    simpa [reward, idealReward, h, nonempty, hr, hw, hi] using hle

/-- The byte-facing trust boundary. The opener verifies provenance against the independent
manifest. None includes missing archives or failed authentication. -/
def archiveReward (noPay : α) (g : Grader α) (m : Manifest)
    (openArchive : Manifest → Bytes → Option Bundle) (bytes : Bytes) : α :=
  ((openArchive m bytes).bind (certify g m)).getD noPay

/-- For arbitrary submitted bytes, a sound opener and independent reference observations
are sufficient. There is no provenance premise about bytes rejected by the opener. -/
theorem archive_reward_le_ideal [LE α] (noPay : α) (floor : ∀ x, noPay ≤ x)
    {g : Grader α} {m : Manifest} {ws : List World} {rs : List ReferenceRun}
    (mono : ComparisonMonotone (g.score m.policy))
    (refs : Pointwise (ReferenceOrigin g.task m) m.slots rs)
    (openArchive : Manifest → Bytes → Option Bundle) (bytes : Bytes)
    (auth : ∀ b, openArchive m bytes = some b → CandidateOrigin g m b ws) :
    archiveReward noPay g m openArchive bytes ≤ idealReward noPay g m rs ws := by
  cases h : openArchive m bytes with
  | none => simpa [archiveReward, h] using floor (idealReward noPay g m rs ws)
  | some b =>
    simpa [archiveReward, reward, h] using reward_le_ideal noPay floor mono (auth b h) refs

/-- Arbitrary worker diagnostics, including claimed times for either side, are invisible
to the campaign scorer when the completed I/O and clock observations are unchanged. -/
theorem worker_reports_irrelevant (g : Grader α) (m : Manifest) (ws : List World)
    (report : World → Bytes) :
    certify g m ⟨m, ws.map (fun w => (w.act (.report (report w))).obs)⟩ =
      certify g m ⟨m, ws.map World.obs⟩ := rfl

/-- Outer wrapper readings alone are compatible with zero work between disclosure and
delivery. Even with a perfect clock no positive universal reference credit follows. -/
theorem wrapper_cannot_certify_positive (start stop credit : Nat) (h : start ≤ stop)
    (pos : 0 < credit) :
    ∃ beginCall endCall : Nat, start ≤ beginCall ∧ beginCall ≤ endCall ∧ endCall ≤ stop ∧
      endCall - beginCall < credit :=
  ⟨start, start, Nat.le_refl _, Nat.le_refl _, h, by omega⟩

#print axioms binds_campaign
#print axioms binds_reference_mode
#print axioms reference_credit_sound
#print axioms committed_score_sound
#print axioms deadline_pass_sound
#print axioms geometric_pass_sound
#print axioms reward_le_ideal
#print axioms archive_reward_le_ideal
#print axioms worker_reports_irrelevant
#print axioms deadline_monotone
#print axioms geometric_monotone
#print axioms wrapper_cannot_certify_positive

end TimingComparison
