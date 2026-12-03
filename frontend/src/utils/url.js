
export const isSafeHttpUrl = (url) => typeof url === 'string' && /^https?:\/\//i.test(url);
