from __future__ import annotations

import argparse
import csv
import json
from dataclasses import dataclass
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from matplotlib.widgets import Button, RadioButtons, Slider
from PIL import Image

WAVELENGTHS = np.arange(380.0, 781.0, 10.0)
DELTA_LAMBDA = 10.0

RGB_TO_XYZ = (1.0 / 0.17697) * np.array(
    [
        [0.49000, 0.31000, 0.20000],
        [0.17697, 0.81240, 0.01063],
        [0.00000, 0.01000, 0.99000],
    ],
    dtype=float,
)
XYZ_TO_RGB = 0.17697 * np.array(
    [
        [2.36461, -0.89654, -0.46807],
        [-0.51517, 1.42641, 0.08876],
        [0.00520, -0.01441, 1.00920],
    ],
    dtype=float,
)

D65 = np.array(
    [
        49.9755, 54.6482, 82.7549, 91.4860, 93.4318, 86.6823,
        104.865, 117.008, 117.812, 114.861, 115.923, 108.811,
        109.354, 107.802, 104.790, 107.689, 104.405, 104.046,
        100.000, 96.3342, 95.7880, 88.6856, 90.0062, 89.5991,
        87.6987, 83.2886, 83.6992, 80.0268, 80.2146, 82.2778,
        78.2842, 69.7213, 71.6091, 74.3490, 61.6040, 69.8856,
        75.0870, 63.5927, 46.4182, 66.8054, 63.3828,
    ],
    dtype=float,
)

@dataclass(frozen=True)
class Scene:
    """Все геометрические и энергетические параметры виртуальной сцены.

    frozen=True запрещает случайно изменить объект Scene после создания. Когда
    пользователь меняет GUI, вместо изменения старой сцены создаётся новая.
    """

    observer: np.ndarray
    view_direction: np.ndarray
    screen_center: np.ndarray
    screen_width_mm: float
    screen_height_mm: float
    width_px: int
    height_px: int
    sphere_center: np.ndarray
    sphere_radius_mm: float
    light_positions: tuple[np.ndarray, np.ndarray]
    light_directions: tuple[np.ndarray, np.ndarray]
    light_intensities: tuple[float, float]

def normalize(v: np.ndarray, axis: int = -1) -> np.ndarray:
    """Превратить вектор в единичный: v_norm = v / |v|.

    np.maximum защищает от деления на ноль. Функция работает как для одного
    вектора, так и для массива векторов, например для всех лучей изображения.
    """
    norm = np.linalg.norm(v, axis=axis, keepdims=True)
    return v / np.maximum(norm, 1e-15)

def make_scene() -> Scene:
    """Создать сцену с исходными параметрами варианта лабораторной."""

    sphere_center = np.array([0.0, 0.0, 1000.0])

    light_positions = (
        np.array([-1800.0, -1000.0, -400.0]),
        np.array([1800.0, 1200.0, -200.0]),
    )

    light_directions = tuple(
        normalize(sphere_center - position) for position in light_positions
    )

    return Scene(
        observer=np.array([0.0, 0.0, -3500.0]),
        view_direction=np.array([0.0, 0.0, 1.0]),
        screen_center=np.array([0.0, 0.0, -2500.0]),
        screen_width_mm=400.0,
        screen_height_mm=400.0,
        width_px=600,
        height_px=600,
        sphere_center=sphere_center,
        sphere_radius_mm=650.0,
        light_positions=light_positions,
        light_directions=light_directions,
        light_intensities=(1800.0, 1250.0),
    )

def load_cmf(xls_path: Path) -> np.ndarray:
    """Загрузить функции сложения цветов CIE 1931 из XLS-файла.

    В результате получается таблица размера 41x3. В каждой строке находятся
    значения x_bar(lambda), y_bar(lambda), z_bar(lambda) для одной длины волны.
    Эти функции можно понимать как чувствительности трёх условных каналов XYZ.
    """

    raw = pd.read_excel(xls_path, sheet_name="XYZ", header=None, engine="xlrd")

    numeric = raw.iloc[:, 3:7].apply(pd.to_numeric, errors="coerce").dropna()
    numeric.columns = ["wavelength", "x_bar", "y_bar", "z_bar"]

    numeric = numeric[
        (numeric["wavelength"] >= 380)
        & (numeric["wavelength"] <= 780)
        & (numeric["wavelength"] % 10 == 0)
    ]

    numeric = numeric.drop_duplicates("wavelength").set_index("wavelength")
    numeric = numeric.reindex(WAVELENGTHS)

    if numeric.isna().any().any() or len(numeric) != len(WAVELENGTHS):
        raise ValueError("The XLS file does not contain complete 380--780 nm data at 10 nm.")

    return numeric[["x_bar", "y_bar", "z_bar"]].to_numpy(dtype=float)

def gaussian(center_nm: float, sigma_nm: float) -> np.ndarray:
    """Построить гладкий спектральный пик гауссовой формы.

    center_nm — длина волны максимума; sigma_nm — ширина пика. Здесь нет
    случайной генерации: при одинаковых параметрах результат всегда одинаков.
    Гауссова форма только приближённо моделирует спектр цветного источника.
    """
    return np.exp(-0.5 * ((WAVELENGTHS - center_nm) / sigma_nm) ** 2)

def normalize_spd_to_intensity(shape: np.ndarray, intensity: float) -> np.ndarray:
    """Масштабировать форму спектра до заданной силы излучения I0.

    SPD (spectral power distribution) — спектральное распределение мощности.
    После нормировки дискретный интеграл спектра равен intensity, то есть
    sum(S(lambda) * Delta_lambda) = I0.
    """

    integral = np.sum(shape) * DELTA_LAMBDA

    return intensity * shape / integral

def make_reflectance() -> np.ndarray:
    """Плавный коэффициент отражения сферы с гауссовым максимумом.

    Постоянная часть сохраняет светлый материал, а гауссиана задаёт
    зависимость Kd от длины волны. Значения остаются в пределах [0, 1].
    """

    # rho(λ) = Kd(λ): доля отражённого света для каждой длины волны.
    # Максимум 0.9 при 535 нм; к краям видимого диапазона отражение плавно падает.
    rho = 0.70 + 0.20 * gaussian(535.0, 200.0)          # <-- отображение задается гаусианой c базовым отражением 0.70б, высотой - 0.20, шириной - 200.0 и пиком около 535 нм 
    #rho = np.full(WAVELENGTHS.shape, 0.90, dtype=float) # <-- отображение Kd задается поросто прямой
    return rho

def make_light_spectra(scene: Scene, variant: str) -> np.ndarray:
    """Получить спектры двух источников для выбранного варианта опыта.

    Результат имеет размер 2x41: первая строка — L1, вторая — L2.
    variant="white" использует D65 для обоих источников;
    variant="colored" использует красный спектр для L1 и синий для L2.
    """

    i1, i2 = scene.light_intensities
    if variant == "white":
        return np.stack(
            [normalize_spd_to_intensity(D65, i1), normalize_spd_to_intensity(D65, i2)]
        )
    if variant == "colored":
        red = gaussian(625.0, 32.0) + 0.08 * gaussian(540.0, 45.0)
        blue = gaussian(455.0, 24.0) + 0.18 * gaussian(525.0, 42.0)

        return np.stack(
            [normalize_spd_to_intensity(red, i1), normalize_spd_to_intensity(blue, i2)]
        )

    raise ValueError(f"Unknown variant: {variant}")

def camera_rays(scene: Scene) -> np.ndarray:
    """Построить луч от наблюдателя через центр каждого пикселя экрана.

    Возвращается массив height_px x width_px x 3. Последняя размерность —
    компоненты единичного направления луча (dx, dy, dz).
    """

    pixel_w = scene.screen_width_mm / scene.width_px
    pixel_h = scene.screen_height_mm / scene.height_px

    x = (
        np.arange(scene.width_px, dtype=float) + 0.5 - scene.width_px / 2.0
    ) * pixel_w

    y = (
        scene.height_px / 2.0 - (np.arange(scene.height_px, dtype=float) + 0.5)
    ) * pixel_h

    xx, yy = np.meshgrid(x, y)

    pixels = np.stack(
        [
            scene.screen_center[0] + xx,
            scene.screen_center[1] + yy,
            np.full_like(xx, scene.screen_center[2]),
        ],
        axis=-1,
    )

    return normalize(pixels - scene.observer)

def intersect_sphere(scene: Scene, rays: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Найти пересечение каждого луча с поверхностью сферы.

    Луч задаётся как P(t)=O+t*d. Подстановка в уравнение сферы
    |P-C|^2=R^2 даёт квадратное уравнение. Поскольку d — единичный вектор,
    ближайший корень равен t=-b-sqrt(b^2-c).

    Возвращаются:
    mask    — попал ли луч в сферу;
    points  — координаты видимой точки поверхности;
    normals — единичные нормали поверхности в этих точках.
    """

    oc = scene.observer - scene.sphere_center

    b = np.sum(rays * oc, axis=-1)
    c = np.dot(oc, oc) - scene.sphere_radius_mm**2

    discriminant = b * b - c
    mask = discriminant >= 0.0

    t = np.full(discriminant.shape, np.nan)

    t[mask] = -b[mask] - np.sqrt(discriminant[mask])

    mask &= t > 0.0

    points = scene.observer + rays * t[..., None]

    normals = normalize(points - scene.sphere_center)
    return mask, points, normals

def geometric_factors(scene: Scene, points: np.ndarray, normals: np.ndarray) -> np.ndarray:
    """Рассчитать геометрический множитель освещения для каждого источника.

    Для точки поверхности и источника используется выражение
    cos(theta_emit) * cos(theta_inc) / r^2.

    cos(theta_emit) учитывает направленность источника;
    cos(theta_inc) — закон Ламберта для падения света на поверхность;
    1/r^2 — закон уменьшения освещённости с расстоянием.
    """

    factors = []
    for position, direction in zip(scene.light_positions, scene.light_directions):
        light_to_point = points - position
        distance_mm = np.linalg.norm(light_to_point, axis=-1)
        light_to_point_hat = light_to_point / np.maximum(distance_mm[..., None], 1e-15)
        point_to_light_hat = -light_to_point_hat

        cos_emission = np.maximum(0.0, np.sum(light_to_point_hat * direction, axis=-1))

        cos_incidence = np.maximum(0.0, np.sum(normals * point_to_light_hat, axis=-1))

        distance_m = distance_mm / 1000.0

        factors.append(cos_emission * cos_incidence / np.maximum(distance_m**2, 1e-15))

    return np.stack(factors, axis=-1)

def spectra_to_xyz(spectra: np.ndarray, cmf: np.ndarray) -> np.ndarray:
    """Преобразовать спектр в три цветовые координаты CIE XYZ.

    Непрерывные интегралы заменены суммами по 41 длине волны:
    X = sum(S(lambda) * x_bar(lambda) * Delta_lambda), аналогично Y и Z.
    Y связан с воспринимаемой яркостью, X и Z несут цветовую информацию.

    einsum суммирует произведения по спектральной оси l. Обозначение ...
    означает любое количество предыдущих осей, например высоту и ширину кадра.
    """
    return np.einsum("...l,lc->...c", spectra, cmf) * DELTA_LAMBDA

def xyz_to_rgb(xyz: np.ndarray) -> np.ndarray:
    """Перевести CIE XYZ в линейное CIE RGB умножением на матрицу."""
    return np.einsum("...c,rc->...r", xyz, XYZ_TO_RGB)

def rgb_to_xyz(rgb: np.ndarray) -> np.ndarray:
    """Выполнить обратный перевод из линейного CIE RGB в CIE XYZ."""
    return np.einsum("...c,rc->...r", rgb, RGB_TO_XYZ)

def render_spectral(
    factors: np.ndarray,
    light_spectra: np.ndarray,
    reflectance: np.ndarray,
    cmf: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Построить image_1 по полному спектральному маршруту.

    Главное отличие маршрута: до последнего этапа в каждом пикселе сохраняются
    все 41 спектральных компонента. Только готовый отражённый спектр переводится
    сначала в XYZ, а затем в RGB.
    """

    incident = np.einsum("...s,sl->...l", factors, light_spectra)

    spectral_radiance = incident * reflectance / np.pi

    xyz = spectra_to_xyz(spectral_radiance, cmf)

    rgb = np.maximum(0.0, xyz_to_rgb(xyz))
    return spectral_radiance, xyz, rgb

def d65_reflectance_rgb(reflectance: np.ndarray, cmf: np.ndarray) -> np.ndarray:
    """Получить трёхкомпонентный RGB-коэффициент отражения сферы.

    Он нужен для упрощённого RGB-маршрута. Цвет поверхности оценивается один
    раз под эталонным белым освещением D65, после чего вместо 41 коэффициента
    Kd(lambda) остаются только три числа: Kd_R, Kd_G и Kd_B.
    """

    d65_xyz = spectra_to_xyz(D65, cmf)

    reflected_xyz = spectra_to_xyz(D65 * reflectance, cmf)

    d65_rgb = xyz_to_rgb(d65_xyz)
    reflected_rgb = xyz_to_rgb(reflected_xyz)

    return np.clip(reflected_rgb / np.maximum(d65_rgb, 1e-15), 0.0, 1.0)

def render_rgb_scene(
    factors: np.ndarray,
    light_spectra: np.ndarray,
    reflectance_rgb: np.ndarray,
    cmf: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    """Построить image_2 по упрощённому RGB-маршруту.

    В отличие от render_spectral, спектры источников сначала сжимаются до трёх
    RGB-компонент. Освещение и отражение затем считаются только в RGB. Метод
    быстрее, но может отличаться от спектрального при цветном освещении.
    """

    source_xyz = spectra_to_xyz(light_spectra, cmf)
    source_rgb = np.maximum(0.0, xyz_to_rgb(source_xyz))

    incident_rgb = np.einsum("...s,sc->...c", factors, source_rgb)

    rgb = np.maximum(0.0, incident_rgb * reflectance_rgb / np.pi)

    xyz = rgb_to_xyz(rgb)
    return xyz, rgb

def to_monitor_rgb(
    rgb_absolute: np.ndarray, mask: np.ndarray, white_rgb: np.ndarray | None = None
) -> tuple[np.ndarray, float]:
    """Нормировать линейный RGB до экранного диапазона целых чисел 0..255.

    Абсолютные значения RGB могут быть намного больше единицы. Деление на
    RGB эталонного D65 делает нейтральную белую сферу белой на мониторе:
    CIE RGB сам по себе не совпадает с мониторным RGB. Затем максимум внутри
    сферы принимается за 255. Фон остаётся чёрным.
    """

    if white_rgb is None:
        white_rgb = np.ones(3)
    white_rgb = np.asarray(white_rgb, dtype=float)
    if white_rgb.shape != (3,) or np.any(white_rgb <= 0):
        raise ValueError("The D65 RGB white point must contain three positive values.")
    balanced_rgb = rgb_absolute / white_rgb
    maximum = float(np.max(balanced_rgb[mask])) if np.any(mask) else 0.0

    normalized = np.zeros_like(rgb_absolute)
    if maximum > 0.0:
        normalized[mask] = np.clip(balanced_rgb[mask] / maximum, 0.0, 1.0)

    return np.rint(255.0 * normalized).astype(np.uint8), maximum

def to_gray(rgb8: np.ndarray) -> np.ndarray:
    """Преобразовать цветное изображение в полутоновое.

    Зелёный канал получает наибольший вес, поскольку зрение человека наиболее
    чувствительно к зелёной области. Это отображение, а не координата Y из XYZ.
    """
    gray = np.einsum("...c,c->...", rgb8.astype(float), [0.299, 0.587, 0.114])
    return np.rint(np.clip(gray, 0.0, 255.0)).astype(np.uint8)

def save_rgb(path: Path, array: np.ndarray) -> None:
    """Сохранить трёхканальный uint8-массив как RGB PNG."""
    Image.fromarray(array, mode="RGB").save(path)

def save_gray(path: Path, array: np.ndarray) -> None:
    """Сохранить одноканальный uint8-массив как полутоновый PNG."""
    Image.fromarray(array, mode="L").save(path)

def save_difference(path: Path, first: np.ndarray, second: np.ndarray, mask: np.ndarray) -> None:
    """Сохранить тепловую карту различий между image_1 и image_2.

    Для каждого пикселя берётся среднее абсолютное отличие каналов R, G и B.
    Чёрный означает отсутствие различий, светлые области — большое различие.
    """

    diff = np.mean(np.abs(first.astype(float) - second.astype(float)), axis=-1)

    diff[~mask] = 0.0

    max_diff = float(np.max(diff))
    normalized = diff / max(max_diff, 1e-15)

    coloured = plt.get_cmap("magma")(normalized)[..., :3]
    coloured[~mask] = 0.0
    Image.fromarray(np.rint(255 * coloured).astype(np.uint8), mode="RGB").save(path)

def comparison_figure(path: Path, image_1: np.ndarray, image_2: np.ndarray, difference: np.ndarray, title: str) -> None:
    """Собрать spectral, RGB и difference в одну сравнительную иллюстрацию."""

    fig, axes = plt.subplots(1, 3, figsize=(12, 4), constrained_layout=True)
    axes[0].imshow(image_1)
    axes[0].set_title("image_1: spectral route")
    axes[1].imshow(image_2)
    axes[1].set_title("image_2: RGB route")
    axes[2].imshow(difference)
    axes[2].set_title("absolute difference")
    for axis in axes:
        axis.axis("off")
    fig.suptitle(title)
    fig.savefig(path, dpi=180, bbox_inches="tight")
    plt.close(fig)

def plot_spectra(path: Path, reflectance: np.ndarray, variants: dict[str, np.ndarray]) -> None:
    """Построить график Kd(lambda) и нормированных спектров источников."""

    fig, axes = plt.subplots(2, 1, figsize=(8.3, 7.0), constrained_layout=True)
    axes[0].plot(WAVELENGTHS, reflectance, color="#2a7f62", linewidth=2.2)
    axes[0].set(title="Diffuse reflectance of the sphere", ylabel=r"$K_d(\lambda)$")
    axes[0].set_ylim(0, 1)
    for name, spectra in variants.items():
        for index, spectrum in enumerate(spectra, start=1):
            relative = spectrum / np.max(spectrum)
            axes[1].plot(WAVELENGTHS, relative, linewidth=2, label=f"{name}, source {index}")
    axes[1].set(
        title="Normalized source spectra",
        xlabel="Wavelength, nm",
        ylabel="Relative intensity",
    )
    axes[1].legend(ncol=2, fontsize=8)
    for axis in axes:
        axis.grid(alpha=0.25)
        axis.set_xlim(380, 780)
    fig.savefig(path, dpi=190, bbox_inches="tight")
    plt.close(fig)

def plot_d65_spectrum(path: Path) -> None:
    """Сохранить отдельную спектрограмму стандартного источника света D65.

    По горизонтали откладывается длина волны в нанометрах, по вертикали —
    относительная спектральная мощность из табличного массива D65. Значения
    относительные: форма кривой важна, а единица измерения абсолютной мощности
    здесь не задаётся.
    """

    fig, axis = plt.subplots(figsize=(8.2, 4.6), constrained_layout=True)

    axis.plot(WAVELENGTHS, D65, color="#e58b13", linewidth=2.6)
    axis.fill_between(WAVELENGTHS, D65, color="#f6c66f", alpha=0.28)

    axis.set(
        title="Спектральное распределение стандартного источника D65",
        xlabel="Длина волны, нм",
        ylabel="Относительная спектральная мощность",
        xlim=(380, 780),
    )
    axis.grid(alpha=0.28)

    fig.savefig(path, dpi=220, bbox_inches="tight")
    plt.close(fig)

def sample_surface_points(scene: Scene) -> dict[str, tuple[np.ndarray, np.ndarray]]:
    """Выбрать три контрольные точки на видимой полусфере.

    Они нужны для численного сравнения яркости Y спектрального и RGB-маршрутов.
    Пары (nx, ny) задают первые компоненты единичной нормали. Отрицательный nz
    выбирает переднюю полусферу, обращённую к наблюдателю на отрицательной Z.
    """
    normals_xy = {
        "center": (0.0, 0.0),
        "upper_left": (-0.45, 0.35),
        "lower_right": (0.40, -0.30),
    }
    result = {}
    for name, (nx, ny) in normals_xy.items():
        nz = -np.sqrt(1.0 - nx * nx - ny * ny)
        normal = np.array([nx, ny, nz])
        point = scene.sphere_center + scene.sphere_radius_mm * normal
        result[name] = (point, normal)
    return result

def point_metrics(
    scene: Scene,
    light_spectra: np.ndarray,
    reflectance: np.ndarray,
    reflectance_rgb: np.ndarray,
    cmf: np.ndarray,
) -> list[dict[str, float | str]]:
    """Рассчитать координату яркости Y в трёх контрольных точках."""

    rows = []
    for name, (point, normal) in sample_surface_points(scene).items():
        factors = geometric_factors(scene, point[None, None, :], normal[None, None, :])

        _, xyz_spectral, _ = render_spectral(factors, light_spectra, reflectance, cmf)
        xyz_rgb, _ = render_rgb_scene(factors, light_spectra, reflectance_rgb, cmf)

        rows.append(
            {
                "point": name,
                "x_mm": float(point[0]),
                "y_mm": float(point[1]),
                "z_mm": float(point[2]),
                "Y_spectral": float(xyz_spectral[0, 0, 1]),
                "Y_rgb": float(xyz_rgb[0, 0, 1]),
            }
        )
    return rows

def render_variant(
    variant: str,
    output_dir: Path,
    scene: Scene,
    mask: np.ndarray,
    factors: np.ndarray,
    cmf: np.ndarray,
    reflectance: np.ndarray,
    reflectance_rgb: np.ndarray,
) -> dict:
    """Полностью обработать один вариант: белые или цветные источники.

    Функция строит оба изображения, полутоновые копии, карту различий,
    сравнительный рисунок и вычисляет численные метрики.
    """

    light_spectra = make_light_spectra(scene, variant)

    _, xyz_1, rgb_1 = render_spectral(factors, light_spectra, reflectance, cmf)

    xyz_2, rgb_2 = render_rgb_scene(factors, light_spectra, reflectance_rgb, cmf)

    white_rgb = xyz_to_rgb(spectra_to_xyz(D65, cmf))
    rgb8_1, scale_1 = to_monitor_rgb(rgb_1, mask, white_rgb)
    rgb8_2, scale_2 = to_monitor_rgb(rgb_2, mask, white_rgb)

    gray_1 = to_gray(rgb8_1)
    gray_2 = to_gray(rgb8_2)

    image_1_path = output_dir / f"{variant}_image_1_spectral.png"
    image_2_path = output_dir / f"{variant}_image_2_rgb_scene.png"
    gray_1_path = output_dir / f"{variant}_image_1_gray.png"
    gray_2_path = output_dir / f"{variant}_image_2_gray.png"
    diff_path = output_dir / f"{variant}_difference.png"
    comparison_path = output_dir / f"comparison_{variant}.png"

    save_rgb(image_1_path, rgb8_1)
    save_rgb(image_2_path, rgb8_2)
    save_gray(gray_1_path, gray_1)
    save_gray(gray_2_path, gray_2)
    save_difference(diff_path, rgb8_1, rgb8_2, mask)

    difference_image = np.array(Image.open(diff_path).convert("RGB"))
    comparison_figure(
        comparison_path,
        rgb8_1,
        rgb8_2,
        difference_image,
        "White sources" if variant == "white" else "Coloured sources",
    )

    a = rgb8_1[mask].astype(float) / 255.0
    b = rgb8_2[mask].astype(float) / 255.0
    abs_diff = np.abs(a - b)

    y1 = xyz_1[..., 1][mask]
    y2 = xyz_2[..., 1][mask]

    metrics = {
        "variant": variant,
        "sphere_pixel_count": int(mask.sum()),
        "normalization_max_rgb_image_1": scale_1,
        "normalization_max_rgb_image_2": scale_2,
        "Y_spectral_min": float(np.min(y1)),
        "Y_spectral_max": float(np.max(y1)),
        "Y_rgb_min": float(np.min(y2)),
        "Y_rgb_max": float(np.max(y2)),
        "mean_abs_monitor_difference": float(np.mean(abs_diff)),
        "max_abs_monitor_difference": float(np.max(abs_diff)),
        "points": point_metrics(
            scene, light_spectra, reflectance, reflectance_rgb, cmf
        ),
    }

    return {"metrics": metrics, "spectra": light_spectra, "images": [rgb8_1, rgb8_2]}

def write_csv(path: Path, all_metrics: list[dict]) -> None:
    """Сохранить яркости контрольных точек в CSV-таблицу."""

    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)

        writer.writerow(
            [
                "variant",
                "point",
                "x_mm",
                "y_mm",
                "z_mm",
                "Y_spectral",
                "Y_rgb",
            ]
        )

        for metrics in all_metrics:
            for point in metrics["points"]:
                writer.writerow(
                    [
                        metrics["variant"],
                        point["point"],
                        point["x_mm"],
                        point["y_mm"],
                        point["z_mm"],
                        point["Y_spectral"],
                        point["Y_rgb"],
                    ]
                )

def scene_from_controls(default_scene: Scene, values: dict[str, float]) -> Scene:
    """Создать новую Scene из текущих значений ползунков GUI.

    Наблюдатель и экран остаются исходными. Пользователь изменяет положения и
    мощности источников, а также радиус сферы.
    """

    sphere_center = default_scene.sphere_center.copy()

    light_positions = (
        np.array([values["l1_x"], values["l1_y"], values["l1_z"]]),
        np.array([values["l2_x"], values["l2_y"], values["l2_z"]]),
    )

    light_directions = tuple(
        normalize(sphere_center - position) for position in light_positions
    )

    return Scene(
        observer=default_scene.observer.copy(),
        view_direction=default_scene.view_direction.copy(),
        screen_center=default_scene.screen_center.copy(),
        screen_width_mm=default_scene.screen_width_mm,
        screen_height_mm=default_scene.screen_height_mm,
        width_px=default_scene.width_px,
        height_px=default_scene.height_px,
        sphere_center=sphere_center,
        sphere_radius_mm=values["radius"],
        light_positions=light_positions,
        light_directions=light_directions,
        light_intensities=(values["i1"], values["i2"]),
    )

def launch_interactive_app(
    output_dir: Path,
    cmf: np.ndarray,
    reflectance: np.ndarray,
    reflectance_rgb: np.ndarray,
) -> None:
    """Открыть Matplotlib GUI для интерактивного исследования сцены."""

    default_scene = make_scene()

    fig = plt.figure(figsize=(15, 8.5))
    fig.canvas.manager.set_window_title("ЛР 3")
    image_axis = fig.add_axes([0.035, 0.08, 0.59, 0.84])
    image_axis.axis("off")

    image_artist = image_axis.imshow(
        np.zeros((default_scene.height_px, default_scene.width_px, 3), dtype=np.uint8)
    )

    fig.text(0.66, 0.965, "Параметры сцены", fontsize=15, fontweight="bold")
    fig.text(0.66, 0.655, "Источники автоматически направлены в центр сферы.", fontsize=9)

    variant_axis = fig.add_axes([0.66, 0.79, 0.14, 0.12], facecolor="#f4f4f4")
    method_axis = fig.add_axes([0.82, 0.79, 0.14, 0.12], facecolor="#f4f4f4")
    view_axis = fig.add_axes([0.66, 0.675, 0.14, 0.09], facecolor="#f4f4f4")
    variant_radio = RadioButtons(variant_axis, ("Белые", "Цветные"), active=0)
    method_radio = RadioButtons(method_axis, ("Спектральный", "RGB-сцена"), active=0)
    view_radio = RadioButtons(view_axis, ("RGB", "Серый"), active=0)
    variant_axis.set_title("Источники", fontsize=10)
    method_axis.set_title("Метод", fontsize=10)
    view_axis.set_title("Отображение", fontsize=10)

    defaults = {
        "l1_x": float(default_scene.light_positions[0][0]),
        "l1_y": float(default_scene.light_positions[0][1]),
        "l1_z": float(default_scene.light_positions[0][2]),
        "i1": float(default_scene.light_intensities[0]),
        "l2_x": float(default_scene.light_positions[1][0]),
        "l2_y": float(default_scene.light_positions[1][1]),
        "l2_z": float(default_scene.light_positions[1][2]),
        "i2": float(default_scene.light_intensities[1]),
        "radius": float(default_scene.sphere_radius_mm),
    }

    slider_specs = [
        ("l1_x", "L1: x, мм", -10000.0, 10000.0, 50.0),
        ("l1_y", "L1: y, мм", -10000.0, 10000.0, 50.0),
        ("l1_z", "L1: z, мм", -10000.0, 10000.0, 50.0),
        ("i1", "L1: I0, Вт/ср", 0.01, 10000.0, 10.0),
        ("l2_x", "L2: x, мм", -10000.0, 10000.0, 50.0),
        ("l2_y", "L2: y, мм", -10000.0, 10000.0, 50.0),
        ("l2_z", "L2: z, мм", -10000.0, 10000.0, 50.0),
        ("i2", "L2: I0, Вт/ср", 0.01, 10000.0, 10.0),
        ("radius", "Радиус, мм", 250.0, 1000.0, 10.0),
    ]

    sliders: dict[str, Slider] = {}
    slider_y = 0.625
    for key, label, minimum, maximum, step in slider_specs:
        axis = fig.add_axes([0.71, slider_y, 0.25, 0.025])
        sliders[key] = Slider(
            axis,
            label,
            minimum,
            maximum,
            valinit=defaults[key],
            valstep=step,
        )
        sliders[key].label.set_fontsize(9)
        sliders[key].valtext.set_fontsize(8)
        slider_y -= 0.047

    calculate_axis = fig.add_axes([0.66, 0.135, 0.14, 0.055])
    save_axis = fig.add_axes([0.82, 0.135, 0.14, 0.055])
    reset_axis = fig.add_axes([0.66, 0.07, 0.14, 0.045])
    close_axis = fig.add_axes([0.82, 0.07, 0.14, 0.045])
    calculate_button = Button(calculate_axis, "Рассчитать", color="#cfe8ff", hovercolor="#a8d4ff")
    save_button = Button(save_axis, "Сохранить", color="#d8f3dc", hovercolor="#b7e4c7")
    reset_button = Button(reset_axis, "Сбросить")
    close_button = Button(close_axis, "Закрыть")
    status_text = fig.text(0.66, 0.015, "", fontsize=9, color="#202020")

    state: dict[str, object] = {
        "image": np.zeros((default_scene.height_px, default_scene.width_px, 3), dtype=np.uint8),
        "variant": "white",
        "method": "spectral",
        "view": "rgb",
    }

    def selected_options() -> tuple[str, str, str]:
        """Преобразовать русские подписи переключателей во внутренние имена."""
        variant = "white" if variant_radio.value_selected == "Белые" else "colored"
        method = "spectral" if method_radio.value_selected == "Спектральный" else "rgb"
        view = "rgb" if view_radio.value_selected == "RGB" else "gray"
        return variant, method, view

    def calculate(_event=None) -> None:
        """Пересчитать и показать изображение по текущим элементам управления."""

        try:
            status_text.set_color("#202020")
            status_text.set_text("Расчёт...")
            fig.canvas.draw_idle()

            values = {key: float(slider.val) for key, slider in sliders.items()}

            scene = scene_from_controls(default_scene, values)
            rays = camera_rays(scene)
            mask, points, normals = intersect_sphere(scene, rays)

            if not np.any(mask):
                raise ValueError("сфера не попала в область изображения")

            factors = geometric_factors(scene, points, normals)
            factors[~mask] = 0.0

            variant, method, view = selected_options()
            light_spectra = make_light_spectra(scene, variant)

            if method == "spectral":
                _, xyz, rgb_absolute = render_spectral(
                    factors, light_spectra, reflectance, cmf
                )
            else:
                xyz, rgb_absolute = render_rgb_scene(
                    factors, light_spectra, reflectance_rgb, cmf
                )

            white_rgb = xyz_to_rgb(spectra_to_xyz(D65, cmf))
            rgb8, normalization_max = to_monitor_rgb(rgb_absolute, mask, white_rgb)

            if view == "gray":
                gray = to_gray(rgb8)
                displayed = np.repeat(gray[..., None], 3, axis=-1)
            else:
                displayed = rgb8

            y_values = xyz[..., 1][mask]

            state.update(
                image=displayed,
                variant=variant,
                method=method,
                view=view,
            )

            image_artist.set_data(displayed)
            variant_title = "белые" if variant == "white" else "цветные"
            method_title = "image_1: спектральный" if method == "spectral" else "image_2: RGB-сцена"
            image_axis.set_title(
                f"{method_title}; источники: {variant_title}", fontsize=13
            )

            status_text.set_text(
                f"Ymin={np.min(y_values):.6f}; Ymax={np.max(y_values):.6f}; "
                f"max RGB={normalization_max:.6f}"
            )
            fig.canvas.draw_idle()
        except Exception as error:
            status_text.set_color("#b00020")
            status_text.set_text(f"Ошибка: {error}")
            fig.canvas.draw_idle()

    def save_current(_event=None) -> None:
        """Сохранить последнее показанное в GUI изображение в папку results."""

        variant = str(state["variant"])
        method = str(state["method"])
        view = str(state["view"])
        path = output_dir / f"interactive_{variant}_{method}_{view}.png"
        save_rgb(path, np.asarray(state["image"], dtype=np.uint8))
        status_text.set_color("#1b5e20")
        status_text.set_text(f"Сохранено: {path.name}")
        fig.canvas.draw_idle()

    def reset(_event=None) -> None:
        """Вернуть все элементы управления к исходным значениям."""

        for slider in sliders.values():
            slider.reset()
        variant_radio.set_active(0)
        method_radio.set_active(0)
        view_radio.set_active(0)
        calculate()

    calculate_button.on_clicked(calculate)
    save_button.on_clicked(save_current)
    reset_button.on_clicked(reset)
    close_button.on_clicked(lambda _event: plt.close(fig))

    calculate()

    plt.show()

def parse_args() -> argparse.Namespace:
    """Разобрать необязательные параметры запуска из командной строки."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--cie",
        type=Path,
        default=Path(__file__).with_name("CIE_XYZ_1931_10nm.xls"),
        help="Path to CIE_XYZ_1931_10nm.xls",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path(__file__).with_name("results"),
        help="Directory for images and numerical results",
    )
    parser.add_argument(
        "--no-gui",
        action="store_true",
        help="Generate all files without opening the interactive application",
    )
    parser.add_argument(
        "--show",
        action="store_true",
        help="Compatibility flag: the interactive application opens by default",
    )
    return parser.parse_args()

def main() -> None:
    """Главная последовательность выполнения лабораторной работы."""

    args = parse_args()
    args.output.mkdir(parents=True, exist_ok=True)

    cmf = load_cmf(args.cie)
    scene = make_scene()

    reflectance = make_reflectance()
    reflectance_rgb = d65_reflectance_rgb(reflectance, cmf)

    rays = camera_rays(scene)
    mask, points, normals = intersect_sphere(scene, rays)
    factors = geometric_factors(scene, points, normals)

    factors[~mask] = 0.0

    variants = {}
    all_metrics = []
    for variant in ("white", "colored"):
        result = render_variant(
            variant,
            args.output,
            scene,
            mask,
            factors,
            cmf,
            reflectance,
            reflectance_rgb,
        )
        variants[variant] = result["spectra"]
        all_metrics.append(result["metrics"])

    plot_spectra(args.output / "spectra_and_reflectance.png", reflectance, variants)

    plot_d65_spectrum(args.output / "d65_spectrum.png")

    spectral_table = pd.DataFrame(
        {
            "wavelength_nm": WAVELENGTHS.astype(int),
            "x_bar": cmf[:, 0],
            "y_bar": cmf[:, 1],
            "z_bar": cmf[:, 2],
            "D65_relative": D65,
            "Kd": reflectance,
            "white_source_1_W_sr_nm": variants["white"][0],
            "white_source_2_W_sr_nm": variants["white"][1],
            "colored_source_1_W_sr_nm": variants["colored"][0],
            "colored_source_2_W_sr_nm": variants["colored"][1],
        }
    )
    spectral_table.to_csv(args.output / "spectral_data.csv", index=False)

    report_spectral_table = spectral_table[
        [
            "wavelength_nm",
            "D65_relative",
            "white_source_1_W_sr_nm",
            "white_source_2_W_sr_nm",
            "colored_source_1_W_sr_nm",
            "colored_source_2_W_sr_nm",
            "Kd",
        ]
    ]
    report_spectral_table.to_csv(args.output / "spectral_table.csv", index=False)

    payload = {
        "scene": {
            "observer_mm": scene.observer.tolist(),
            "screen_center_mm": scene.screen_center.tolist(),
            "screen_width_mm": scene.screen_width_mm,
            "screen_height_mm": scene.screen_height_mm,
            "resolution_px": [scene.width_px, scene.height_px],
            "sphere_center_mm": scene.sphere_center.tolist(),
            "sphere_radius_mm": scene.sphere_radius_mm,
            "light_positions_mm": [p.tolist() for p in scene.light_positions],
            "light_directions": [d.tolist() for d in scene.light_directions],
            "light_intensities_W_per_sr": list(scene.light_intensities),
        },
        "reflectance_rgb_D65": reflectance_rgb.tolist(),
        "variants": all_metrics,
    }

    with (args.output / "metrics.json").open("w", encoding="utf-8") as stream:
        json.dump(payload, stream, ensure_ascii=False, indent=2)

    write_csv(args.output / "brightness_points.csv", all_metrics)

    print(json.dumps(payload, ensure_ascii=False, indent=2))

    if not args.no_gui:
        launch_interactive_app(args.output, cmf, reflectance, reflectance_rgb)

if __name__ == "__main__":
    main()
