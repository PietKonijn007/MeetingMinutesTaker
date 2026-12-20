import { writable } from 'svelte/store';
import { api } from '$lib/api.js';

/** How many proposed actions wait for a yes or no, in all meetings. */
const count = writable(0);
export const reviewCount = { subscribe: count.subscribe };

let timer;

/** Ask the server again. Several calls in a row become one request. */
export function refreshReviewCount() {
  clearTimeout(timer);
  timer = setTimeout(async () => {
    try {
      count.set((await api.getActionItems({ proposal_state: 'proposed', limit: 1 })).total);
    } catch {
      // Keep the last number: the pages themselves report that the server is away.
    }
  }, 150);
}
