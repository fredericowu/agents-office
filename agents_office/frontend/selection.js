// The selection (the followed avatar) across the server's refreshes. Pure: no DOM, no three.js, so `node` can test it.
//
// A snapshot rebuilds the roster from scratch (and any other refresh may reorder it), so the selection is judged by one thing only:
// is the selected occupant still in the roster, by id, wherever it now sits? Order, the 2 s `players` frame and other agents' events
// never decide it. Only a real departure clears it, and then the person is told (`leftMessage`), never silently thrown to Free.

// 'none': nothing is selected (not in follow mode). 'keep': the avatar is still here. 'lost': it left the roster.
export function reconcileFollow(mode, followName, has) {
  if (mode !== 'follow' || !followName) return 'none';
  return has(followName) ? 'keep' : 'lost';
}

export const leftMessage = (disp) => `${disp || 'The selected avatar'} left the office, so the selection was cleared`;

export const dismissedMessage = (disp) => `${disp || 'The avatar'} dismissed from the office`;
