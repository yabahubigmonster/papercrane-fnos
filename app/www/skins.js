/*
 * 小纸鹤皮肤注册表（唯一数据源，纯原生 JS，无依赖）。
 *
 * 如何新增一套皮肤：
 * 1. 在此注册一项：在下方 SKIN_LIST 中按显示顺序添加 { id, name, desc, badge? }（id 使用唯一小写英文标识）；
 * 2. 在 style.css 末尾「皮肤系统」对应皮肤分区添加 `:root[data-skin="<id>"]` 深色变量、
 *    `:root[data-skin="<id>"][data-theme="light"]` 浅色变量及必要规则（可复制文件内的新皮肤模板注释）；
 * 3. 跑皮肤回归测试：确认各皮肤在深浅色、1440/390 宽度下无回归。
 */
(() => {
  "use strict";

  const STORAGE_KEY = "papercrane.skin";
  const DEFAULT_SKIN = "minimal";

  const SKIN_LIST = Object.freeze([
    Object.freeze({ id: "minimal", name: "极简风", desc: "浅色极简 + 毛玻璃导航", badge: "默认" }),
    Object.freeze({ id: "glass", name: "高斯模糊", desc: "高斯模糊毛玻璃通透质感" }),
  ]);

  function has(id) {
    return typeof id === "string" && SKIN_LIST.some(item => item.id === id);
  }

  function normalize(id) {
    return has(id) ? id : DEFAULT_SKIN;
  }

  function get(id) {
    return SKIN_LIST.find(item => item.id === id) || null;
  }

  function ids() {
    return SKIN_LIST.map(item => item.id);
  }

  function readStored() {
    try {
      return normalize(window.localStorage.getItem(STORAGE_KEY));
    } catch (_) {
      return DEFAULT_SKIN;
    }
  }

  function writeStored(id) {
    try {
      window.localStorage.setItem(STORAGE_KEY, normalize(id));
      return true;
    } catch (_) {
      return false;
    }
  }

  window.PapercraneSkins = Object.freeze({
    STORAGE_KEY,
    DEFAULT_SKIN,
    list: SKIN_LIST,
    ids,
    has,
    normalize,
    get,
    readStored,
    writeStored,
  });
})();
