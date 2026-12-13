/- A generation identifies a particular saved baseline, even if a branch
   later returns to the same commit. Each checkout has its own generation. -/
structure Checkpoint where
  revision : Nat
  generation : Nat
  deriving DecidableEq

def finish (daily saved complete : Bool) (start current : Checkpoint) (head : Nat) : Checkpoint :=
  if daily && saved && complete && decide (current = start) then
    ⟨head, current.generation + 1⟩
  else current

variable (d s c : Bool) (a b : Checkpoint) (h : Nat)

theorem weeklyKeepsState : finish false s c a b h = b := by simp [finish]
theorem failedSaveKeepsState : finish d false c a b h = b := by simp [finish]
theorem incompleteKeepsState : finish d s false a b h = b := by simp [finish]
theorem staleKeepsState (stale : b ≠ a) : finish d s c a b h = b := by simp [finish, stale]
theorem successAdvances : finish true true true a a h = ⟨h, a.generation + 1⟩ := by simp [finish]

theorem lateWriterCannotUndoSuccess (olderHead : Nat) :
    let updated := finish true true true a a h
    finish true true true a updated olderHead = updated := by
  apply staleKeepsState
  cases a
  simp [finish]

theorem independentPartial :
    (finish true true true a a h, finish true true false b b h) =
    (⟨h, a.generation + 1⟩, b) := by simp [finish]

-- Emit observations for the runtime comparison. The stale case has the same revision.
def main : IO Unit := do
  for daily in [false, true] do
    for saved in [false, true] do
      for complete in [false, true] do
        for current in [false, true] do
          for peerComplete in [false, true] do
            let start : Checkpoint := ⟨0, 0⟩
            let now := if current then start else {start with generation := 1}
            let result := finish daily saved complete start now 1
            let peer := finish daily saved peerComplete start start 1
            IO.println s!"{daily} {saved} {complete} {current} {peerComplete} {result.revision} {peer.revision}"
