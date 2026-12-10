// 为 ShotX 截图覆盖层提供「光标下是哪个窗口」。
//
// 普通 Wayland 客户端拿不到其他窗口的位置；这里借 GNOME Shell 在
// compositor 进程里的权限，按坐标从窗口栈顶往下找，跳过 ShotX 自己的
// 全屏覆盖层，返回窗口矩形、app id 和标题。

import Gio from 'gi://Gio';
import Meta from 'gi://Meta';

import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';

const BUS_NAME = 'io.github.shotx.Picker';
const OBJECT_PATH = '/io/github/shotx/Picker';
const INTERFACE = 'io.github.shotx.Picker';
const OVERLAY_TITLE = 'shotx-selection-overlay';

const INTERFACE_XML = `
<node>
  <interface name="${INTERFACE}">
    <method name="WindowAt">
      <arg type="d" direction="in" name="x"/>
      <arg type="d" direction="in" name="y"/>
      <arg type="i" direction="out" name="left"/>
      <arg type="i" direction="out" name="top"/>
      <arg type="i" direction="out" name="width"/>
      <arg type="i" direction="out" name="height"/>
      <arg type="s" direction="out" name="app_id"/>
      <arg type="s" direction="out" name="title"/>
    </method>
  </interface>
</node>`;

const SELECTABLE_TYPES = [
    Meta.WindowType.NORMAL,
    Meta.WindowType.DIALOG,
    Meta.WindowType.MODAL_DIALOG,
    Meta.WindowType.UTILITY,
];

function selectable(win) {
    if (!win || win.minimized || win.is_hidden())
        return false;
    if (!win.showing_on_its_workspace())
        return false;

    if ((win.get_title?.() || '') === OVERLAY_TITLE)
        return false;

    // 旧版应用可能没设覆盖层标题；ShotX 自己的全屏窗口也不能被选中。
    const wmClass = (win.get_wm_class?.() || '').toLowerCase();
    if (wmClass.includes('shotx') && win.is_fullscreen?.())
        return false;

    return SELECTABLE_TYPES.includes(win.get_window_type());
}

function appId(win) {
    return win.get_gtk_application_id?.() ||
           win.get_sandboxed_app_id?.() ||
           win.get_wm_class?.() ||
           '';
}

function topmostWindowAt(x, y) {
    const candidates = [];
    const seen = new Set();
    for (const actor of global.get_window_actors()) {
        const win = actor?.get_meta_window?.();
        if (!win || seen.has(win) || !selectable(win))
            continue;
        seen.add(win);
        candidates.push(win);
    }

    // sort_windows_by_stacking 返回从低到高；从末尾往前找才是顶层。
    const stacked = global.display.sort_windows_by_stacking(candidates);
    for (let i = stacked.length - 1; i >= 0; i--) {
        const win = stacked[i];
        const rect = win.get_frame_rect();
        if (x >= rect.x && x < rect.x + rect.width &&
            y >= rect.y && y < rect.y + rect.height)
            return win;
    }
    return null;
}

class PickerService {
    constructor() {
        this._dbus = Gio.DBusExportedObject.wrapJSObject(INTERFACE_XML, this);
    }

    export() {
        try {
            this._dbus.export(Gio.DBus.session, OBJECT_PATH);
        } catch (e) {
            logError(e, 'ShotX 窗口识别：导出 D-Bus 对象失败');
        }
    }

    unexport() {
        try {
            this._dbus.unexport();
        } catch (e) {
            logError(e, 'ShotX 窗口识别：撤销 D-Bus 对象失败');
        }
    }

    WindowAt(x, y) {
        const win = topmostWindowAt(x, y);
        if (!win)
            return [0, 0, 0, 0, '', ''];
        const rect = win.get_frame_rect();
        return [
            Math.round(rect.x),
            Math.round(rect.y),
            Math.round(rect.width),
            Math.round(rect.height),
            appId(win),
            win.get_title?.() || '',
        ];
    }
}

export default class ShotxWindowPickerExtension extends Extension {
    enable() {
        this._service = new PickerService();
        this._service.export();
        this._ownerId = Gio.bus_own_name(
            Gio.BusType.SESSION,
            BUS_NAME,
            Gio.BusNameOwnerFlags.NONE,
            null,
            null,
            () => {
                this._ownerId = 0;
            });
    }

    disable() {
        if (this._ownerId) {
            Gio.bus_unown_name(this._ownerId);
            this._ownerId = 0;
        }
        if (this._service) {
            this._service.unexport();
            this._service = null;
        }
    }
}
