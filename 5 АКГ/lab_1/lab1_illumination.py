from __future__ import annotations

import argparse
import csv
import math
from dataclasses import dataclass
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import numpy as np
from PIL import Image
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
from matplotlib.figure import Figure


@dataclass
class Parameters:
    H: float = 2000.0
    W: float = 2000.0
    Hres: int = 600
    Wres: int = 600
    xL: float = 300.0
    yL: float = -200.0
    zL: float = 1200.0
    I0: float = 800.0
    xC: float = 0.0
    yC: float = 0.0
    R: float = 700.0


def validate_parameters(p: Parameters) -> None:
    if not (100 <= p.H <= 10000 and 100 <= p.W <= 10000):
        raise ValueError("H и W должны быть в диапазоне 100...10000 мм.")
    if not (200 <= p.Hres <= 800 and 200 <= p.Wres <= 800):
        raise ValueError("Hres и Wres должны быть в диапазоне 200...800 пикселей.")
    if not (-10000 <= p.xL <= 10000 and -10000 <= p.yL <= 10000):
        raise ValueError("xL и yL должны быть в диапазоне -10000...10000 мм.")
    if not (100 <= p.zL <= 10000):
        raise ValueError("zL должен быть в диапазоне 100...10000 мм.")
    if not (0.01 <= p.I0 <= 10000):
        raise ValueError("I0 должен быть в диапазоне 0.01...10000 Вт/ср.")
    if p.R <= 0:
        raise ValueError("Радиус R должен быть положительным.")

    px_x = p.W / p.Wres
    px_y = p.H / p.Hres
    if not math.isclose(px_x, px_y, rel_tol=1e-9, abs_tol=1e-9):
        raise ValueError(
            "Пиксели должны быть квадратными: W/Wres должно быть равно H/Hres."
        )

    if p.xC - p.R < -p.W / 2 or p.xC + p.R > p.W / 2:
        raise ValueError("Круг выходит за границы изображения по оси X.")
    if p.yC - p.R < -p.H / 2 or p.yC + p.R > p.H / 2:
        raise ValueError("Круг выходит за границы изображения по оси Y.")


def illuminance_at(x_mm: np.ndarray | float, y_mm: np.ndarray | float, p: Parameters):
    """Calculate E on plane z=0 for a Lambertian point source.

    The source has radiant intensity I(theta) = I0*cos(theta).  The plane normal
    and the source optical axis are both along Z, therefore the incidence angle
    equals theta.  Hence

        E = I(theta) * cos(theta) / r^2
          = I0 * cos^2(theta) / r^2.

    Distances are converted from millimetres to metres, so E is obtained in W/m^2.
    """
    dx = (np.asarray(x_mm, dtype=float) - p.xL) / 1000.0
    dy = (np.asarray(y_mm, dtype=float) - p.yL) / 1000.0
    z = p.zL / 1000.0

    r2 = dx * dx + dy * dy + z * z
    cos_theta = z / np.sqrt(r2)
    return p.I0 * cos_theta * cos_theta / r2


def calculate_distribution(p: Parameters):
    validate_parameters(p)

    dx = p.W / p.Wres
    dy = p.H / p.Hres

    x = np.linspace(-p.W / 2 + dx / 2, p.W / 2 - dx / 2, p.Wres)
    y = np.linspace(-p.H / 2 + dy / 2, p.H / 2 - dy / 2, p.Hres)
    X, Y = np.meshgrid(x, y)

    E = illuminance_at(X, Y, p)
    mask = (X - p.xC) ** 2 + (Y - p.yC) ** 2 <= p.R ** 2
    E_masked = np.where(mask, E, 0.0)

    values = E[mask]
    stats = {
        "max": float(values.max()),
        "min": float(values.min()),
        "mean": float(values.mean()),
        "pixels_inside_circle": int(values.size),
        "pixel_size_mm": float(dx),
    }
    return x, y, X, Y, E_masked, mask, stats


def normalize_to_uint8(E_masked: np.ndarray, mask: np.ndarray) -> np.ndarray:
    result = np.zeros(E_masked.shape, dtype=np.uint8)
    if np.any(mask):
        max_value = float(E_masked[mask].max())
        if max_value > 0:
            scaled = np.clip(E_masked[mask] / max_value * 255.0, 0.0, 255.0)
            result[mask] = np.rint(scaled).astype(np.uint8)
    return result


def five_control_points(p: Parameters):
    points = [
        ("Центр круга", p.xC, p.yC),
        ("X = xC + R", p.xC + p.R, p.yC),
        ("X = xC - R", p.xC - p.R, p.yC),
        ("Y = yC + R", p.xC, p.yC + p.R),
        ("Y = yC - R", p.xC, p.yC - p.R),
    ]
    return [
        (name, x, y, float(illuminance_at(x, y, p)))
        for name, x, y in points
    ]


def save_result_image(path: str | Path, p: Parameters) -> tuple[dict, np.ndarray]:
    _, _, _, _, E_masked, mask, stats = calculate_distribution(p)
    img = normalize_to_uint8(E_masked, mask)
    Image.fromarray(img, mode="L").save(path)
    return stats, img


def save_preview_figure(path: str | Path, p: Parameters) -> None:
    x, y, _, _, E_masked, mask, stats = calculate_distribution(p)
    fig = Figure(figsize=(7.2, 6.0), dpi=160)
    ax = fig.add_subplot(111)
    data = np.ma.masked_where(~mask, E_masked)
    im = ax.imshow(
        data,
        extent=[-p.W / 2, p.W / 2, -p.H / 2, p.H / 2],
        origin="lower",
        cmap="gray",
        interpolation="nearest",
    )
    ax.scatter([p.xL], [p.yL], marker="x", s=55, label="Проекция источника")
    ax.set_title("Распределение освещенности в пределах круга")
    ax.set_xlabel("X, мм")
    ax.set_ylabel("Y, мм")
    ax.set_aspect("equal")
    ax.legend(loc="upper right")
    cbar = fig.colorbar(im, ax=ax)
    cbar.set_label("E, Вт/м²")
    fig.tight_layout()
    FigureCanvasAgg(fig).print_png(path)


def save_section_figure(path: str | Path, p: Parameters) -> None:
    xs = np.linspace(p.xC - p.R, p.xC + p.R, 1000)
    ys = np.full_like(xs, p.yC)
    E = illuminance_at(xs, ys, p)

    fig = Figure(figsize=(8.0, 4.4), dpi=160)
    ax = fig.add_subplot(111)
    ax.plot(xs, E)
    ax.set_title("Сечение распределения через центр круга (y = yC)")
    ax.set_xlabel("X, мм")
    ax.set_ylabel("E, Вт/м²")
    ax.grid(True, alpha=0.3)
    fig.tight_layout()
    FigureCanvasAgg(fig).print_png(path)


def save_results_csv(path: str | Path, p: Parameters, stats: dict) -> None:
    rows = five_control_points(p)
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f, delimiter=";")
        writer.writerow(["Параметр/точка", "X, мм", "Y, мм", "E, Вт/м^2"])
        for name, x, y, e in rows:
            writer.writerow([name, f"{x:.6f}", f"{y:.6f}", f"{e:.9f}"])
        writer.writerow([])
        writer.writerow(["Максимум в круге", "", "", f"{stats['max']:.9f}"])
        writer.writerow(["Минимум в круге", "", "", f"{stats['min']:.9f}"])
        writer.writerow(["Среднее в круге", "", "", f"{stats['mean']:.9f}"])


class IlluminationApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("ЛР 1 — Расчет освещенности от точечного источника")
        self.geometry("1220x760")
        self.minsize(1100, 680)

        self.params_vars: dict[str, tk.StringVar] = {}
        self.current_image: np.ndarray | None = None
        self.current_params: Parameters | None = None
        self.current_stats: dict | None = None

        self._build_ui()
        self._load_defaults()
        self.calculate()

    def _build_ui(self):
        root = ttk.Frame(self, padding=10)
        root.pack(fill="both", expand=True)

        left = ttk.LabelFrame(root, text="Параметры", padding=10)
        left.pack(side="left", fill="y", padx=(0, 10))

        fields = [
            ("H", "Высота H, мм"),
            ("W", "Ширина W, мм"),
            ("Hres", "Hres, пикс"),
            ("Wres", "Wres, пикс"),
            ("xL", "xL, мм"),
            ("yL", "yL, мм"),
            ("zL", "zL, мм"),
            ("I0", "I0, Вт/ср"),
            ("xC", "xC, мм"),
            ("yC", "yC, мм"),
            ("R", "R, мм"),
        ]
        for row, (key, label) in enumerate(fields):
            ttk.Label(left, text=label).grid(row=row, column=0, sticky="w", pady=3)
            var = tk.StringVar()
            self.params_vars[key] = var
            ttk.Entry(left, textvariable=var, width=16).grid(
                row=row, column=1, sticky="ew", padx=(8, 0), pady=3
            )

        button_row = len(fields)
        ttk.Button(left, text="Рассчитать", command=self.calculate).grid(
            row=button_row, column=0, columnspan=2, sticky="ew", pady=(12, 4)
        )
        ttk.Button(left, text="Сохранить PNG", command=self.save_png).grid(
            row=button_row + 1, column=0, columnspan=2, sticky="ew", pady=4
        )

        self.stats_text = tk.Text(left, width=34, height=15, wrap="word")
        self.stats_text.grid(row=button_row + 2, column=0, columnspan=2, pady=(12, 0))
        self.stats_text.configure(state="disabled")

        right = ttk.Frame(root)
        right.pack(side="left", fill="both", expand=True)

        self.figure = Figure(figsize=(8.4, 6.5), dpi=100)
        self.ax_image = self.figure.add_subplot(211)
        self.ax_slice = self.figure.add_subplot(212)
        self.figure.tight_layout(pad=2.2)
        self.canvas = FigureCanvasTkAgg(self.figure, master=right)
        self.canvas.get_tk_widget().pack(fill="both", expand=True)

    def _load_defaults(self):
        p = Parameters()
        for key in self.params_vars:
            self.params_vars[key].set(str(getattr(p, key)))

    def _read_params(self) -> Parameters:
        try:
            return Parameters(
                H=float(self.params_vars["H"].get()),
                W=float(self.params_vars["W"].get()),
                Hres=int(self.params_vars["Hres"].get()),
                Wres=int(self.params_vars["Wres"].get()),
                xL=float(self.params_vars["xL"].get()),
                yL=float(self.params_vars["yL"].get()),
                zL=float(self.params_vars["zL"].get()),
                I0=float(self.params_vars["I0"].get()),
                xC=float(self.params_vars["xC"].get()),
                yC=float(self.params_vars["yC"].get()),
                R=float(self.params_vars["R"].get()),
            )
        except ValueError as exc:
            raise ValueError("Все поля должны содержать корректные числовые значения.") from exc

    def calculate(self):
        try:
            p = self._read_params()
            _, _, _, _, E_masked, mask, stats = calculate_distribution(p)
        except Exception as exc:
            messagebox.showerror("Ошибка параметров", str(exc))
            return

        self.current_params = p
        self.current_stats = stats
        self.current_image = normalize_to_uint8(E_masked, mask)

        self.ax_image.clear()
        data = np.ma.masked_where(~mask, E_masked)
        self.ax_image.imshow(
            data,
            extent=[-p.W / 2, p.W / 2, -p.H / 2, p.H / 2],
            origin="lower",
            cmap="gray",
            interpolation="nearest",
        )
        self.ax_image.scatter([p.xL], [p.yL], marker="x", s=45)
        self.ax_image.set_title("Распределение освещенности в пределах круга")
        self.ax_image.set_xlabel("X, мм")
        self.ax_image.set_ylabel("Y, мм")
        self.ax_image.set_aspect("equal")

        xs = np.linspace(p.xC - p.R, p.xC + p.R, 1000)
        Es = illuminance_at(xs, np.full_like(xs, p.yC), p)
        self.ax_slice.clear()
        self.ax_slice.plot(xs, Es)
        self.ax_slice.set_title("Сечение через центр круга: y = yC")
        self.ax_slice.set_xlabel("X, мм")
        self.ax_slice.set_ylabel("E, Вт/м²")
        self.ax_slice.grid(True, alpha=0.3)

        self.figure.tight_layout(pad=2.0)
        self.canvas.draw()

        rows = five_control_points(p)
        text = [
            f"Размер пикселя: {stats['pixel_size_mm']:.6f} мм",
            f"Пикселей внутри круга: {stats['pixels_inside_circle']}",
            "",
            f"Emax = {stats['max']:.6f} Вт/м²",
            f"Emin = {stats['min']:.6f} Вт/м²",
            f"Emean = {stats['mean']:.6f} Вт/м²",
            "",
            "Контрольные точки:",
        ]
        for name, x, y, e in rows:
            text.append(f"{name}: ({x:.1f}; {y:.1f}) → {e:.6f}")

        self.stats_text.configure(state="normal")
        self.stats_text.delete("1.0", "end")
        self.stats_text.insert("1.0", "\n".join(text))
        self.stats_text.configure(state="disabled")

    def save_png(self):
        if self.current_image is None:
            messagebox.showwarning("Нет результата", "Сначала выполните расчет.")
            return
        path = filedialog.asksaveasfilename(
            title="Сохранить изображение",
            defaultextension=".png",
            filetypes=[("PNG", "*.png")],
            initialfile="illumination.png",
        )
        if not path:
            return
        Image.fromarray(self.current_image, mode="L").save(path)
        messagebox.showinfo("Готово", f"Изображение сохранено:\n{path}")


def build_demo(output_dir: str | Path) -> None:
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    p = Parameters()

    stats, _ = save_result_image(out / "illumination.png", p)
    save_preview_figure(out / "illumination_preview.png", p)
    save_section_figure(out / "section_plot.png", p)
    save_results_csv(out / "calculation_results.csv", p, stats)

    print("Demo parameters:", p)
    print("Stats:", stats)
    for row in five_control_points(p):
        print(row)


def main():
    parser = argparse.ArgumentParser(description="ЛР 1: расчет освещенности на плоскости")
    parser.add_argument(
        "--demo",
        metavar="DIR",
        help="Сформировать демонстрационные результаты без запуска GUI",
    )
    args = parser.parse_args()

    if args.demo:
        build_demo(args.demo)
    else:
        app = IlluminationApp()
        app.mainloop()


if __name__ == "__main__":
    main()
