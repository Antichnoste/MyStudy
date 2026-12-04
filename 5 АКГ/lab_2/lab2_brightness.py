import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from dataclasses import dataclass
import numpy as np
import matplotlib.pyplot as plt


@dataclass
class Params:
    H: float = 2000.0
    W: float = 2000.0
    Hres: int = 600
    Wres: int = 600
    xO: float = 400.0
    yO: float = -250.0
    zO: float = 5000.0
    dOx: float = -400.0
    dOy: float = 250.0
    dOz: float = -3700.0
    xC: float = 0.0
    yC: float = 0.0
    zC: float = 1300.0
    R: float = 650.0
    xL1: float = -700.0
    yL1: float = -400.0
    zL1: float = 3500.0
    dL1x: float = 700.0
    dL1y: float = 400.0
    dL1z: float = -2200.0
    I01: float = 900.0
    xL2: float = 800.0
    yL2: float = 250.0
    zL2: float = 3000.0
    dL2x: float = -800.0
    dL2y: float = -250.0
    dL2z: float = -1700.0
    I02: float = 650.0
    kd: float = 0.65
    ks: float = 0.85
    ke: float = 70.0


def _normalize(v, axis=-1, eps=1e-12):
    n = np.linalg.norm(v, axis=axis, keepdims=True)
    return v / np.maximum(n, eps)


def _camera_basis(direction):
    forward = _normalize(np.asarray(direction, dtype=float))
    up_guess = np.array([0.0, 1.0, 0.0])
    if abs(float(np.dot(forward, up_guess))) > 0.98:
        up_guess = np.array([1.0, 0.0, 0.0])
    right = _normalize(np.cross(forward, up_guess))
    up = _normalize(np.cross(right, forward))
    return forward, right, up


def _light_data(p: Params):
    return [
        (
            np.array([p.xL1, p.yL1, p.zL1], dtype=float),
            _normalize(np.array([p.dL1x, p.dL1y, p.dL1z], dtype=float)),
            p.I01,
        ),
        (
            np.array([p.xL2, p.yL2, p.zL2], dtype=float),
            _normalize(np.array([p.dL2x, p.dL2y, p.dL2z], dtype=float)),
            p.I02,
        ),
    ]


def _screen_rays(p: Params):
    observer = np.array([p.xO, p.yO, p.zO], dtype=float)
    center = np.array([p.xC, p.yC, p.zC], dtype=float)
    forward, right, up = _camera_basis([p.dOx, p.dOy, p.dOz])
    screen_distance = float(np.linalg.norm(center - observer))
    screen_center = observer + forward * screen_distance

    u = np.linspace(-p.W / 2, p.W / 2, p.Wres)
    v = np.linspace(-p.H / 2, p.H / 2, p.Hres)
    U, Vscreen = np.meshgrid(u, v)
    screen_points = (
        screen_center[None, None, :]
        + U[..., None] * right[None, None, :]
        + Vscreen[..., None] * up[None, None, :]
    )
    ray_dirs = _normalize(screen_points - observer[None, None, :])
    return u, v, observer, ray_dirs


def _intersect_sphere(observer, ray_dirs, center, radius):
    oc = observer - center
    half_b = np.sum(ray_dirs * oc[None, None, :], axis=-1)
    c = float(np.dot(oc, oc) - radius * radius)
    disc = half_b * half_b - c
    sqrt_disc = np.sqrt(np.maximum(disc, 0.0))
    t1 = -half_b - sqrt_disc
    t2 = -half_b + sqrt_disc
    t = np.where(t1 > 1e-9, t1, np.where(t2 > 1e-9, t2, np.nan))
    mask = (disc >= 0.0) & np.isfinite(t)
    t_safe = np.where(mask, t, 0.0)
    points = observer[None, None, :] + t_safe[..., None] * ray_dirs
    return points, mask


def calculate_brightness(p: Params):
    u, v, observer, ray_dirs = _screen_rays(p)
    center = np.array([p.xC, p.yC, p.zC], dtype=float)
    P, mask = _intersect_sphere(observer, ray_dirs, center, p.R)

    L_total = np.zeros(mask.shape, dtype=float)
    norm = np.zeros(mask.shape, dtype=np.uint8)

    if not np.any(mask):
        L_total[:] = np.nan
        return u, v, P, L_total, norm, mask, (0.0, 0.0)

    N = _normalize(P - center[None, None, :])
    Vdir = _normalize(observer[None, None, :] - P)

    for light_pos, light_axis, I0 in _light_data(p):
        to_light = light_pos[None, None, :] - P
        r_mm = np.linalg.norm(to_light, axis=-1)
        Ldir = to_light / np.maximum(r_mm[..., None], 1e-12)

        from_light_to_point = -Ldir
        cos_theta = np.clip(
            np.sum(from_light_to_point * light_axis[None, None, :], axis=-1),
            0.0,
            1.0,
        )
        I = I0 * cos_theta

        cos_sigma = np.clip(np.sum(N * Ldir, axis=-1), 0.0, 1.0)
        r_m = r_mm / 1000.0
        E = I * cos_sigma / np.maximum(r_m * r_m, 1e-12)

        Hvec = _normalize(Vdir + Ldir)
        ndoth = np.clip(np.sum(N * Hvec, axis=-1), 0.0, 1.0)
        f = p.kd + p.ks * np.power(ndoth, p.ke)
        L_total += E * f / np.pi

    L_total[~mask] = np.nan
    minL = float(np.nanmin(L_total))
    maxL = float(np.nanmax(L_total))

    if maxL > 0.0:
        scaled = np.nan_to_num(L_total / maxL * 255.0, nan=0.0)
        norm = np.clip(scaled, 0.0, 255.0).astype(np.uint8)

    return u, v, P, L_total, norm, mask, (minL, maxL)


def brightness_at_point(p: Params, point):
    P = np.asarray(point, dtype=float)
    center = np.array([p.xC, p.yC, p.zC], dtype=float)
    observer = np.array([p.xO, p.yO, p.zO], dtype=float)
    N = _normalize(P - center)
    Vdir = _normalize(observer - P)
    total = 0.0

    for light_pos, light_axis, I0 in _light_data(p):
        to_light = light_pos - P
        r_mm = float(np.linalg.norm(to_light))
        Ldir = to_light / max(r_mm, 1e-12)
        from_light_to_point = -Ldir
        cos_theta = float(np.clip(np.dot(from_light_to_point, light_axis), 0.0, 1.0))
        I = I0 * cos_theta
        cos_sigma = float(np.clip(np.dot(N, Ldir), 0.0, 1.0))
        E = I * cos_sigma / max((r_mm / 1000.0) ** 2, 1e-12)
        Hvec = _normalize(Vdir + Ldir)
        ndoth = float(np.clip(np.dot(N, Hvec), 0.0, 1.0))
        f = p.kd + p.ks * ndoth ** p.ke
        total += E * f / np.pi

    return float(total)


def sample_points(P, L_total, mask):
    rows, cols = np.where(mask)
    r0, r1 = int(rows.min()), int(rows.max())
    c0, c1 = int(cols.min()), int(cols.max())
    targets = [
        ((r0 + r1) / 2.0, (c0 + c1) / 2.0),
        ((r0 + r1) / 2.0, c0 + 0.72 * (c1 - c0)),
        (r0 + 0.30 * (r1 - r0), c0 + 0.35 * (c1 - c0)),
    ]
    coords = np.column_stack([rows, cols])
    result = []
    used = set()
    for tr, tc in targets:
        order = np.argsort((coords[:, 0] - tr) ** 2 + (coords[:, 1] - tc) ** 2)
        for idx in order:
            rr, cc = map(int, coords[idx])
            if (rr, cc) not in used:
                used.add((rr, cc))
                point = P[rr, cc]
                result.append((float(point[0]), float(point[1]), float(point[2]), float(L_total[rr, cc])))
                break
    return result


def save_result_png(filename, p: Params, norm, mask):
    rgba = np.zeros((p.Hres, p.Wres, 4), dtype=np.uint8)
    rgba[..., 0] = norm
    rgba[..., 1] = norm
    rgba[..., 2] = norm
    rgba[..., 3] = np.where(mask, 255, 0).astype(np.uint8)
    plt.imsave(filename, rgba, origin='lower')


def save_preview(filename, p: Params, norm, mask):
    data = np.ma.array(norm, mask=~mask)
    fig, ax = plt.subplots(figsize=(7.2, 6.4), dpi=160)
    cmap = plt.cm.gray.copy()
    cmap.set_bad('white')
    ax.imshow(
        data,
        cmap=cmap,
        origin='lower',
        extent=[-p.W / 2, p.W / 2, -p.H / 2, p.H / 2],
        vmin=0,
        vmax=255,
    )
    ax.set_title('Распределение яркости на сфере')
    ax.set_xlabel('u экрана, мм')
    ax.set_ylabel('v экрана, мм')
    ax.set_aspect('equal')
    ax.grid(alpha=0.18)
    fig.tight_layout()
    fig.savefig(filename, bbox_inches='tight')
    plt.close(fig)


class App(tk.Tk):
    GROUPS = [
        ('Экран', [
            ('H', 'Высота H, мм'), ('W', 'Ширина W, мм'),
            ('Hres', 'Hres, пикс'), ('Wres', 'Wres, пикс'),
        ]),
        ('Наблюдатель', [
            ('xO', 'xO, мм'), ('yO', 'yO, мм'), ('zO', 'zO, мм'),
            ('dOx', 'направление X'), ('dOy', 'направление Y'), ('dOz', 'направление Z'),
        ]),
        ('Сфера', [
            ('xC', 'xC, мм'), ('yC', 'yC, мм'), ('zC', 'zC, мм'), ('R', 'R, мм'),
        ]),
        ('Источник 1', [
            ('xL1', 'xL1, мм'), ('yL1', 'yL1, мм'), ('zL1', 'zL1, мм'),
            ('dL1x', 'направление X'), ('dL1y', 'направление Y'), ('dL1z', 'направление Z'),
            ('I01', 'I01, Вт/ср'),
        ]),
        ('Источник 2', [
            ('xL2', 'xL2, мм'), ('yL2', 'yL2, мм'), ('zL2', 'zL2, мм'),
            ('dL2x', 'направление X'), ('dL2y', 'направление Y'), ('dL2z', 'направление Z'),
            ('I02', 'I02, Вт/ср'),
        ]),
        ('Материал', [
            ('kd', 'kd'), ('ks', 'ks'), ('ke', 'ke (блеск)'),
        ]),
    ]

    def __init__(self):
        super().__init__()
        self.title('АКГ ЛР2 — яркость сферы')
        self.params = Params()
        self.entries = {}
        self.last = None
        self._build()

    def _build(self):
        controls = ttk.Frame(self, padding=10)
        controls.grid(row=0, column=0, sticky='nsew')
        output = ttk.Frame(self, padding=10)
        output.grid(row=0, column=1, sticky='nsew')
        self.columnconfigure(0, weight=0)
        self.columnconfigure(1, weight=1)
        self.rowconfigure(0, weight=1)

        canvas = tk.Canvas(controls, highlightthickness=0)
        scrollbar = ttk.Scrollbar(controls, orient='vertical', command=canvas.yview)
        scroll_frame = ttk.Frame(canvas)
        scroll_frame.bind('<Configure>', lambda e: canvas.configure(scrollregion=canvas.bbox('all')))
        canvas.create_window((0, 0), window=scroll_frame, anchor='nw')
        canvas.configure(yscrollcommand=scrollbar.set, width=340, height=760)
        canvas.grid(row=0, column=0, columnspan=2, sticky='nsew')
        scrollbar.grid(row=0, column=2, sticky='ns')
        controls.rowconfigure(0, weight=1)
        controls.columnconfigure(0, weight=1)

        for title, fields in self.GROUPS:
            frame = ttk.LabelFrame(scroll_frame, text=title, padding=10)
            frame.pack(fill='x', expand=True, pady=(0, 8))
            for i, (name, label) in enumerate(fields):
                ttk.Label(frame, text=label).grid(row=i, column=0, sticky='w', padx=(0, 8), pady=3)
                entry = ttk.Entry(frame, width=18)
                entry.insert(0, str(getattr(self.params, name)))
                entry.grid(row=i, column=1, sticky='ew', pady=3)
                self.entries[name] = entry
            frame.columnconfigure(1, weight=1)

        ttk.Button(controls, text='Рассчитать', command=self.calculate).grid(row=1, column=0, sticky='ew', pady=(10, 3), padx=(0, 4))
        ttk.Button(controls, text='Сохранить PNG', command=self.save_png).grid(row=1, column=1, sticky='ew', pady=(10, 3), padx=(4, 0))

        self.info = tk.Text(output, width=58, height=30, state='disabled')
        self.info.pack(fill='both', expand=True)
        self.info.configure(font=('TkFixedFont', 10))
        self._set_info('')

    def _read_params(self):
        kwargs = {}
        for _, fields in self.GROUPS:
            for name, _ in fields:
                raw = self.entries[name].get().strip().replace(',', '.')
                kwargs[name] = int(raw) if name in ('Hres', 'Wres') else float(raw)
        p = Params(**kwargs)

        if not (200 <= p.Hres <= 800 and 200 <= p.Wres <= 800):
            raise ValueError('Hres и Wres должны быть от 200 до 800.')
        if p.H <= 0 or p.W <= 0:
            raise ValueError('Размеры экрана должны быть положительными.')
        if abs(p.W / p.Wres - p.H / p.Hres) > 1e-9:
            raise ValueError('Пиксели должны быть квадратными: W/Wres = H/Hres.')
        if p.R <= 0:
            raise ValueError('Радиус сферы должен быть положительным.')

        observer = np.array([p.xO, p.yO, p.zO], dtype=float)
        center = np.array([p.xC, p.yC, p.zC], dtype=float)
        if np.linalg.norm(observer - center) <= p.R:
            raise ValueError('Наблюдатель должен находиться вне сферы.')
        if np.linalg.norm([p.dOx, p.dOy, p.dOz]) < 1e-12:
            raise ValueError('Вектор направления наблюдателя не может быть нулевым.')
        if np.linalg.norm([p.dL1x, p.dL1y, p.dL1z]) < 1e-12:
            raise ValueError('Вектор направления источника 1 не может быть нулевым.')
        if np.linalg.norm([p.dL2x, p.dL2y, p.dL2z]) < 1e-12:
            raise ValueError('Вектор направления источника 2 не может быть нулевым.')
        if p.I01 < 0 or p.I02 < 0:
            raise ValueError('Сила излучения не может быть отрицательной.')
        return p

    def _set_info(self, text):
        self.info.configure(state='normal')
        self.info.delete('1.0', 'end')
        self.info.insert('1.0', text)
        self.info.configure(state='disabled')

    def calculate(self):
        try:
            self.params = self._read_params()
            u, v, P, L, norm, mask, extrema = calculate_brightness(self.params)
            self.last = (u, v, P, L, norm, mask, extrema)

            p = self.params
            observer_dir = _normalize(np.array([p.dOx, p.dOy, p.dOz], dtype=float))
            light1_dir = _normalize(np.array([p.dL1x, p.dL1y, p.dL1z], dtype=float))
            light2_dir = _normalize(np.array([p.dL2x, p.dL2y, p.dL2z], dtype=float))

            txt = [
                'Расчёт выполнен.',
                '',
                f'Направление наблюдателя: ({observer_dir[0]:.3f}, {observer_dir[1]:.3f}, {observer_dir[2]:.3f})',
                f'Ось источника 1:        ({light1_dir[0]:.3f}, {light1_dir[1]:.3f}, {light1_dir[2]:.3f})',
                f'Ось источника 2:        ({light2_dir[0]:.3f}, {light2_dir[1]:.3f}, {light2_dir[2]:.3f})',
                '',
            ]

            fig, ax = plt.subplots(figsize=(7, 6))
            cmap = plt.cm.gray.copy()
            cmap.set_bad('white')
            data = np.ma.array(norm, mask=~mask)
            ax.imshow(
                data,
                cmap=cmap,
                origin='lower',
                extent=[-p.W / 2, p.W / 2, -p.H / 2, p.H / 2],
                vmin=0,
                vmax=255,
            )
            ax.set_title('Распределение яркости на сфере')
            ax.set_xlabel('u экрана, мм')
            ax.set_ylabel('v экрана, мм')
            ax.set_aspect('equal')

            if np.any(mask):
                rows = sample_points(P, L, mask)
                txt.extend([
                    f'Lmin = {extrema[0]:.6f}',
                    f'Lmax = {extrema[1]:.6f}',
                    '',
                    'Три точки видимой части сферы:',
                ])
                for i, (xx, yy, zz, val) in enumerate(rows, 1):
                    txt.append(f'{i}: P=({xx:.1f}, {yy:.1f}, {zz:.1f}) мм; L={val:.6f}')
            else:
                txt.extend([
                    'Сфера не попадает в поле зрения наблюдателя.',
                    'Показан пустой кадр.',
                ])
                ax.text(
                    0.5,
                    0.5,
                    'Сфера вне поля зрения',
                    transform=ax.transAxes,
                    ha='center',
                    va='center',
                    fontsize=14,
                    bbox=dict(boxstyle='round,pad=0.4', facecolor='white', edgecolor='gray', alpha=0.9),
                )

            self._set_info('\n'.join(txt))
            plt.show()
        except Exception as e:
            messagebox.showerror('Ошибка', str(e))

    def save_png(self):
        if self.last is None:
            messagebox.showinfo('Нет результата', 'Сначала выполните расчёт.')
            return
        filename = filedialog.asksaveasfilename(defaultextension='.png', filetypes=[('PNG', '*.png')])
        if filename:
            save_result_png(filename, self.params, self.last[4], self.last[5])
            messagebox.showinfo('Сохранено', filename)


if __name__ == '__main__':
    App().mainloop()
