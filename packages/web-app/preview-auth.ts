// Local preview only. The mock API accepts no credentials and never forwards requests.
export { UserProvider, useUser } from "./src/auth/UserContext";

export const OIDCProvider = {
  build: () => ({
    getIdToken: async () => "local-preview",
    getUser: async () => undefined,
  }),
};
