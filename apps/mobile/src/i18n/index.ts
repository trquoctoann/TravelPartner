import i18next, { type i18n as I18nInstance } from "i18next";
import { initReactI18next } from "react-i18next";

import { en } from "./en";

export const DEFAULT_LOCALE = "en";

export function createMobileI18n(): I18nInstance {
  const instance = i18next.createInstance();
  void instance.use(initReactI18next).init({
    lng: DEFAULT_LOCALE,
    fallbackLng: DEFAULT_LOCALE,
    interpolation: {
      // React Native Text elements do not interpret HTML; escaping would corrupt Unicode strings.
      escapeValue: false,
    },
    resources: {
      en: {
        translation: en,
      },
    },
  });
  return instance;
}

export const mobileI18n = createMobileI18n();
