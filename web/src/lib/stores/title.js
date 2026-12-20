import { writable } from 'svelte/store';

/**
 * What the page is about, such as a meeting's title, for the browser tab.
 * Set it through an effect that clears it again, so the next page starts empty.
 */
export const pageTitle = writable('');
