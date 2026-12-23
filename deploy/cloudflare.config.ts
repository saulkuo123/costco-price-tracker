// 只上傳建好的靜態網站：cd deploy && cf deploy ../site
export default {
  worker: {
    name: "shopping-notes",
    compatibilityDate: "2026-12-24",
    workersDev: true,
    previewUrls: false,
  },
};
