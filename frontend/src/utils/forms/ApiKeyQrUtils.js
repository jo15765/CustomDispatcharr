
export const API_KEY_QR_VERSION = 1;
export const API_KEY_QR_TYPE = 'user_api_key';

export const API_KEY_QR_MAX_BYTES = 400;

const utf8Length = (text) => new TextEncoder().encode(text).length;

export const buildUserApiKeyQrPayload = ({
  apiKey,
  baseUrl,
  username,
  firstName,
  lastName,
  email,
}) => ({
  v: API_KEY_QR_VERSION,
  type: API_KEY_QR_TYPE,
  api_key: apiKey,
  base_url: baseUrl,
  username: username || '',
  first_name: firstName || '',
  last_name: lastName || '',
  email: email || '',
});

export const buildUserApiKeyQrValue = (fields) => {
  const full = JSON.stringify(buildUserApiKeyQrPayload(fields));
  if (utf8Length(full) <= API_KEY_QR_MAX_BYTES) {
    return full;
  }

  return JSON.stringify(
    buildUserApiKeyQrPayload({
      apiKey: fields.apiKey,
      baseUrl: fields.baseUrl,
    })
  );
};
