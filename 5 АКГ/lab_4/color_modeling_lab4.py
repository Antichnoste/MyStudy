"""ЛР4: интерактивное построение спектральной сцены из линейного CIE RGB.

Поток данных: параметры окна -> Scene -> RGB источников и поверхности ->
восстановленные спектры -> 41-канальное изображение -> XYZ -> RGB -> PNG.
Исходная сцена ЛР3 рассчитывается отдельно, чтобы сравнить результат ЛР4.

Запуск приложения: python color_modeling_lab4.py
Пакетный расчёт двух исходных сцен: python color_modeling_lab4.py --no-gui
Нужны numpy, scipy, pandas, matplotlib, Pillow; для чтения XLS также xlrd.
"""
from __future__ import annotations  # Аннотации типов не вычисляются сразу при загрузке файла.

import argparse  # Чтение параметров командной строки: --cie, --output, --no-gui.
import csv  # Запись табличных спектров и яркости контрольных точек.
import json  # Сохранение параметров сцены и итоговых метрик.
from pathlib import Path  # Пути к XLS и выходным файлам на любой ОС.

import matplotlib.pyplot as plt  # Сохранение сравнительных графиков в PNG.
import numpy as np  # Векторы, массивы пикселей и спектров, линейная алгебра.
from scipy.optimize import minimize  # Восстановление спектра по трём координатам XYZ.

import lab3_reference as old  # Геометрия, таблица D65 и эталонные расчёты ЛР3.


def rgb_to_xyz_exact(rgb: np.ndarray) -> np.ndarray:
    """Получить XYZ из RGB, точно обратив матрицу XYZ→RGB из ЛР3.

    Табличная матрица RGB→XYZ округлена; её применение могло бы дать
    небольшую ошибку даже для белого отражателя с Kd=(1, 1, 1).
    """
    # np.linalg.solve решает M·XYZ=RGB; транспонирование поддерживает и 1, и 2 источника.
    return np.linalg.solve(old.XYZ_TO_RGB, np.asarray(rgb, dtype=float).T).T


def recover_spectrum(target_xyz: np.ndarray, matrix: np.ndarray,
                     prior: np.ndarray, upper: float | None = None) -> np.ndarray:
    """Решить min ||s-prior||² + 3||D²s||² при A s=XYZ, 0<=s<=upper.

    Входная матрица 3x41 уже включает шаг 10 нм. Нормировка переменной
    и трёх ограничений улучшает точность при разных уровнях интенсивности.
    prior задаёт единственный ответ среди метамеров. Исходный спектр
    из ЛР3 сюда не передаётся.
    """
    # Оптимизатор работает с массивами float; вектор prior содержит 41 значение.
    prior = np.asarray(prior, dtype=float)
    target_xyz = np.asarray(target_xyz, dtype=float)
    # При большой яркости делим спектр на scale, чтобы численные значения были умеренными.
    # Для Kd верхняя граница равна 1, поэтому дополнительный масштаб не нужен.
    scale = max(float(np.max(prior)), 1.0) if upper is None else 1.0
    a = matrix * scale  # После замены s_исходный=scale·s получаем A·s=XYZ.
    b = target_xyz.copy()  # Правые части трёх ограничений: нужные X, Y и Z.
    # Нормируем каждую строку системы отдельно; 1e-12 защищает от деления на ноль.
    row_scale = np.maximum(np.linalg.norm(a, axis=1), 1e-12)
    a = a / row_scale[:, None]
    b = b / row_scale
    p = prior / scale  # Начальная гладкая форма в тех же единицах, что переменная s.
    d2 = np.diff(np.eye(prior.size), n=2, axis=0)  # Матрица вторых разностей спектра.
    q = np.eye(prior.size) + 3.0 * (d2.T @ d2)  # Матрица квадратичной целевой функции.
    low_high = (0.0, None if upper is None else upper / scale)  # Физические границы.

    def objective(s):
        err = s - p  # Насколько кандидат отличается от выбранного гладкого приора.
        # Первый член сохраняет близость к prior, второй штрафует резкие изгибы.
        return 0.5 * float(err @ err + 3.0 * (d2 @ s) @ (d2 @ s))

    def gradient(s):
        return q @ s - p  # Аналитический градиент ускоряет SLSQP.

    # SLSQP ищет неотрицательный спектр, точно сохраняющий заданные XYZ.
    # np.clip делает стартовую точку допустимой по границам.
    solution = minimize(objective, np.clip(p, 0.0, low_high[1]), jac=gradient,
                        method='SLSQP', bounds=[low_high] * prior.size,
                        constraints=[{'type': 'eq', 'fun': lambda s: a @ s - b,
                                      'jac': lambda s: a}],
                        options={'ftol': 1e-12, 'maxiter': 700})
    spectrum = solution.x * scale  # Возвращаем физический масштаб после оптимизации.
    # Проверяем XYZ в исходных единицах: формальный успех SLSQP сам по себе недостаточен.
    relative_error = np.linalg.norm(matrix @ spectrum - target_xyz) / max(
        np.linalg.norm(target_xyz), 1e-12)
    if not solution.success or relative_error > 2e-6:
        raise RuntimeError(f'Не удалось восстановить спектр: {solution.message}, '
                           f'ошибка XYZ={relative_error:.3g}')
    return spectrum


def reconstruct_sources(source_rgb: np.ndarray, cmf: np.ndarray) -> np.ndarray:
    """Для каждого источника восстановить 41 значение SPD из трёх CIE RGB."""
    # Сумма S(λ)·CMF(λ)·10 нм даёт три координаты XYZ.
    matrix = cmf.T * old.DELTA_LAMBDA
    spectra = []  # Отдельный результат для L1 и L2.
    for rgb in source_rgb:
        target = rgb_to_xyz_exact(rgb)  # Целевые XYZ именно этого источника.
        # Ровный положительный приор соответствует источнику равной энергии.
        prior = np.full(41, target[1] / max(np.sum(matrix[1]), 1e-12))
        spectra.append(recover_spectrum(target, matrix, prior))
    return np.stack(spectra)  # Форма (2, 41): два источника, 41 длина волны.


def reconstruct_reflectance(kd_rgb: np.ndarray, cmf: np.ndarray) -> np.ndarray:
    """Восстановить спектральное отражение Kd(λ) из RGB под светом D65."""
    d65_rgb = old.xyz_to_rgb(old.spectra_to_xyz(old.D65, cmf))  # RGB белого эталона.
    target_rgb = kd_rgb * d65_rgb  # RGB света, отражённого сферой при D65.
    target_xyz = rgb_to_xyz_exact(target_rgb)  # Требуемый цвет отражённого света.
    # Здесь неизвестная величина — Kd(λ), поэтому D65 входит в матрицу A.
    matrix = cmf.T * (old.D65 * old.DELTA_LAMBDA)
    prior = np.full(41, target_xyz[1] / np.sum(matrix[1]))  # Ровное начальное Kd.
    return recover_spectrum(target_xyz, matrix, prior, upper=1.0)  # 0≤Kd≤1.


def surface_metrics(scene, original_spd, reconstructed_spd, original_kd,
                    reconstructed_kd, kd_rgb, cmf):
    """Сравнить абсолютную яркость Y в трёх точках видимой полусферы."""
    rows = []  # Одна строка таблицы для каждой контрольной точки.
    for name, (point, normal) in old.sample_surface_points(scene).items():
        # Геометрический множитель зависит от нормали, положения и направления света.
        # Дополнительные оси дают форму массива (1 пиксель, 1 пиксель, 3 координаты).
        geo = old.geometric_factors(scene, point[None, None, :], normal[None, None, :])
        # У render_spectral возвращаются спектр, XYZ и RGB; [1] выбирает XYZ.
        orig_xyz = old.render_spectral(geo, original_spd, original_kd, cmf)[1][0, 0]
        rec_xyz = old.render_spectral(geo, reconstructed_spd, reconstructed_kd, cmf)[1][0, 0]
        # Эталонный RGB-маршрут ЛР3 сразу считает цвет без спектра в пикселе.
        rgb_xyz = old.render_rgb_scene(geo, original_spd, kd_rgb, cmf)[0][0, 0]
        # Индекс 1 у XYZ — координата Y, которая здесь используется как яркость.
        rows.append({'point': name, 'x_mm': float(point[0]),
                     'y_mm': float(point[1]), 'z_mm': float(point[2]),
                     'Y_image_1': float(orig_xyz[1]), 'Y_image_2': float(rgb_xyz[1]),
                     'Y_image_A': float(rec_xyz[1])})
    return rows


def plot_comparison(path: Path, images: list[np.ndarray], variant: str):
    """Сохранить рядом три изображения для наглядного сравнения методов."""
    # Один ряд из трёх панелей: два метода ЛР3 и результат восстановления ЛР4.
    fig, axes = plt.subplots(1, 3, figsize=(12, 4.2), constrained_layout=True)
    for ax, image, title in zip(axes, images,
            ('image_1 · спектральная ЛР3', 'image_2 · RGB ЛР3', 'image_A · реконструкция ЛР4')):
        ax.imshow(image)  # Массив uint8 уже подготовлен для экрана.
        ax.set_title(title, fontsize=10)
        ax.axis('off')  # Координаты пикселей на рисунке не нужны.
    fig.suptitle('Белые источники D65' if variant == 'white' else 'Цветные источники')
    fig.savefig(path, dpi=170)  # Экспортируем рисунок в PNG.
    plt.close(fig)  # Освобождаем память после сохранения.


def approximate_cmf() -> np.ndarray:
    """Аналитическая аппроксимация CIE 1931 2° на сетке 380..780/10 нм.

    Это запасной вариант для запуска без XLS. Для отчётных чисел следует
    загрузить заданную преподавателем таблицу CIE_XYZ_1931_10nm.xls.
    """
    wavelength = old.WAVELENGTHS  # 41 значение: 380, 390, ..., 780 нм.

    def peak(center, left, right):
        # Разные ширины слева и справа позволяют описать несимметричный пик CMF.
        width = np.where(wavelength < center, left, right)
        return np.exp(-0.5 * ((wavelength - center) * width) ** 2)

    # Суммы гауссовых кривых приближают табличные x̄, ȳ и z̄ CIE 1931.
    # Они используются только если точный XLS недоступен.
    x = (0.362 * peak(442.0, 0.0624, 0.0374)
         + 1.056 * peak(599.8, 0.0264, 0.0323)
         - 0.065 * peak(501.1, 0.0490, 0.0382))
    y = (0.821 * peak(568.8, 0.0213, 0.0247)
         + 0.286 * peak(530.9, 0.0613, 0.0322))
    z = (1.217 * peak(437.0, 0.0845, 0.0278)
         + 0.681 * peak(459.0, 0.0385, 0.0725))
    return np.stack((x, y, z), axis=1)  # Строки — λ, столбцы — X/Y/Z.


def load_cmf(path: Path | None) -> tuple[np.ndarray, str]:
    """Загрузить XLS либо вернуть явно помеченную приближённую CMF-таблицу."""
    implicit = path is None  # Пользователь передал путь сам или использован путь по умолчанию?
    if path is None:
        # По умолчанию ищем таблицу преподавателя рядом с этим скриптом.
        default = Path(__file__).with_name('CIE_XYZ_1931_10nm.xls')
        if not default.is_file():
            # Приложение остаётся работоспособным без XLS, но числа будут приближёнными.
            return approximate_cmf(), 'аппроксимация CIE 1931 (XLS не найден)'
        path = default
    if not path.is_file():
        # Ошибку в явно указанном пути лучше показать, чем скрывать аппроксимацией.
        raise FileNotFoundError(f'Таблица CIE не найдена: {path}')
    try:
        # Парсер ЛР3 знает расположение листа XYZ и колонок в заданном XLS.
        return old.load_cmf(path), str(path)
    except ImportError as error:
        # xlrd нужен именно для старого формата .xls.
        if implicit:
            return approximate_cmf(), 'аппроксимация CIE 1931 (установите xlrd для XLS)'
        raise RuntimeError('Для чтения XLS установите xlrd: python -m pip install xlrd') from error


def preset_rgb_per_watt(cmf: np.ndarray, variant: str) -> np.ndarray:
    """Взять цвета источников из ЛР3 и пересчитать их на единичную мощность."""
    scene = old.make_scene()  # Исходные положения и мощности сцены ЛР3.
    spectra = old.make_light_spectra(scene, variant)  # Эталонные белые или цветные SPD.
    intensities = np.asarray(scene.light_intensities)[:, None]  # Форма (2, 1) для деления.
    # При новом I0 в окне единичный RGB позже умножается на выбранную мощность.
    return old.xyz_to_rgb(old.spectra_to_xyz(spectra / intensities, cmf))


SCREEN_KEYS = ('screen_w', 'screen_h', 'width_px', 'height_px')
SCREEN_NAMES = {
    'screen_w': 'W', 'screen_h': 'H',
    'width_px': 'Wres', 'height_px': 'Hres',
}


def complete_screen_values(given: dict[str, float], automatic: str) -> dict[str, float]:
    """Найти один параметр из W/Wres = H/Hres по трём заданным.

    Разрешение должно оставаться целым: округление произвольной дроби нарушило
    бы условие квадратного пикселя, поэтому такое сочетание выдаёт ошибку.
    """
    if automatic not in SCREEN_KEYS:
        raise ValueError('Выберите один параметр экрана для автоматического расчёта')
    expected = set(SCREEN_KEYS) - {automatic}
    if set(given) != expected:
        raise ValueError('Для расчёта нужны остальные три параметра экрана')
    values = dict(given)
    for key in expected:
        value = values[key]
        minimum, maximum = (200, 800) if key.endswith('_px') else (100, 10000)
        if not np.isfinite(value) or not minimum <= value <= maximum:
            raise ValueError(f'{SCREEN_NAMES[key]}: допустимо от {minimum} до {maximum}')
        if key.endswith('_px') and not float(value).is_integer():
            raise ValueError(f'{SCREEN_NAMES[key]}: требуется целое число пикселей')

    # Из равенства W/Wres = H/Hres выражаем выбранную неизвестную величину.
    if automatic == 'screen_w':
        computed = values['screen_h'] * values['width_px'] / values['height_px']
    elif automatic == 'screen_h':
        computed = values['screen_w'] * values['height_px'] / values['width_px']
    elif automatic == 'width_px':
        computed = values['screen_w'] * values['height_px'] / values['screen_h']
    else:
        computed = values['screen_h'] * values['width_px'] / values['screen_w']

    if not np.isfinite(computed):
        raise ValueError(f'Не удалось вычислить {SCREEN_NAMES[automatic]}')
    if automatic.endswith('_px'):
        nearest = round(computed)
        if not np.isclose(computed, nearest, rtol=0, atol=1e-9):
            raise ValueError(f'Авто {SCREEN_NAMES[automatic]} = {computed:.6g} пикс.; '
                             'для квадратного пикселя требуется целое разрешение')
        computed = float(nearest)
    minimum, maximum = (200, 800) if automatic.endswith('_px') else (100, 10000)
    if not minimum <= computed <= maximum:
        raise ValueError(f'Авто {SCREEN_NAMES[automatic]} = {computed:.6g}: '
                         f'допустимо от {minimum} до {maximum}')
    values[automatic] = float(computed)
    return values


def scene_from_values(values: dict[str, float]) -> old.Scene:
    """Собрать и проверить сцену из полей приложения."""
    def in_range(key, minimum, maximum):
        """Проверить одно числовое поле на конечность и допустимый диапазон."""
        value = values[key]
        if not np.isfinite(value) or not minimum <= value <= maximum:
            raise ValueError(f'{key}: допустимо от {minimum:g} до {maximum:g}')
        return value

    # Эти интервалы взяты из задания ЛР4.
    for key in ('screen_w', 'screen_h'):
        in_range(key, 100, 10000)
    for key in ('width_px', 'height_px'):
        in_range(key, 200, 800)
        if not values[key].is_integer():
            raise ValueError(f'{key}: требуется целое число пикселей')
    # Физический размер пикселя обязан совпадать по горизонтали и вертикали.
    pixel_w = values['screen_w'] / values['width_px']
    pixel_h = values['screen_h'] / values['height_px']
    if not np.isclose(pixel_w, pixel_h, rtol=1e-8):
        raise ValueError('Шаг пикселя по X и Y должен совпадать: W/Wres = H/Hres')
    # Проверяем координаты, мощности и радиус до геометрических вычислений.
    for key in ('sphere_x', 'sphere_y', 'l1_x', 'l1_y', 'l2_x', 'l2_y'):
        in_range(key, -10000, 10000)
    in_range('sphere_z', 0, 10000)
    for key in ('l1_z', 'l2_z'):
        in_range(key, -10000, 10000)
    for key in ('i1', 'i2'):
        in_range(key, 0.01, 10000)
    radius = in_range('radius', 1, 10000)
    center = np.array([values['sphere_x'], values['sphere_y'], values['sphere_z']])
    # Оба положения хранятся как трёхмерные векторы [x, y, z].
    lights = tuple(np.array([values[f'l{k}_x'], values[f'l{k}_y'], values[f'l{k}_z']])
                   for k in (1, 2))
    # Источник внутри сферы дал бы некорректное направление и модель освещения.
    if any(np.linalg.norm(light - center) <= radius for light in lights):
        raise ValueError('Источник света должен находиться вне сферы')
    observer_z, screen_z = values['observer_z'], values['screen_z']
    if not all(np.isfinite([observer_z, screen_z])):
        raise ValueError('Координаты наблюдателя и экрана должны быть конечными')
    # Луч должен сначала пройти через плоскость экрана, затем попасть в сферу.
    if not observer_z < screen_z < center[2] - radius:
        raise ValueError('Должно выполняться z наблюдателя < z экрана < передний край сферы')
    # Создаём новый неизменяемый объект сцены, передаваемый функциям ЛР3.
    return old.Scene(
        observer=np.array([0., 0., observer_z]),
        view_direction=np.array([0., 0., 1.]),
        screen_center=np.array([0., 0., screen_z]),
        screen_width_mm=values['screen_w'], screen_height_mm=values['screen_h'],
        width_px=int(values['width_px']), height_px=int(values['height_px']),
        sphere_center=center, sphere_radius_mm=radius,
        light_positions=lights,
        # Оси ламбертовских источников всегда направлены в центр сферы.
        light_directions=tuple(old.normalize(center - light) for light in lights),
        light_intensities=(values['i1'], values['i2']),
    )


def calculate(scene: old.Scene, cmf: np.ndarray, variant: str,
              rgb_per_watt: np.ndarray, kd_rgb: np.ndarray) -> dict:
    """Пересчитать всю сцену и вернуть данные для окна и сохранения.

    images[0] — спектральное image_1 ЛР3;
    images[1] — упрощённое RGB image_2 ЛР3; 
    images[2] — восстановленное из введённого RGB image_A ЛР4.
    """
    # Приводим введённые значения к NumPy-массивам для матричных операций.
    rgb_per_watt = np.asarray(rgb_per_watt, dtype=float)
    kd_rgb = np.asarray(kd_rgb, dtype=float)
    # У каждого из двух источников должны быть ровно R, G и B.
    if rgb_per_watt.shape != (2, 3) or not np.all(np.isfinite(rgb_per_watt)):
        raise ValueError('Для каждого источника нужны три конечные CIE RGB-координаты')
    # Отражение — доля энергии, поэтому его коэффициенты не выходят за 0..1.
    if kd_rgb.shape != (3,) or not np.all(np.isfinite(kd_rgb)) or np.any((kd_rgb < 0) | (kd_rgb > 1)):
        raise ValueError('Каждый RGB-коэффициент отражения должен лежать в [0, 1]')
    if variant not in ('white', 'colored'):
        raise ValueError('Неизвестный вариант источников')

    # RGB в полях окна заданы на 1 Вт/ср; здесь получаем полные RGB каждого L_i.
    input_rgb = rgb_per_watt * np.asarray(scene.light_intensities)[:, None]
    # ЛР4: строим 41-значные спектры по трём RGB каждого источника и поверхности.
    reconstructed_spd = reconstruct_sources(input_rgb, cmf)
    reconstructed_kd = reconstruct_reflectance(kd_rgb, cmf)
    # ЛР3: оригинальные спектры нужны только для эталонных изображений и сравнения.
    original_spd = old.make_light_spectra(scene, variant)
    original_kd = old.make_reflectance()
    # Для каждого пикселя проводим луч от наблюдателя через экран к сфере.
    rays = old.camera_rays(scene)
    mask, points, normals = old.intersect_sphere(scene, rays)
    # Маска отмечает пиксели сферы. Касание края означает, что сфера обрезана.
    if not mask.any() or mask[0].any() or mask[-1].any() or mask[:, 0].any() or mask[:, -1].any():
        raise ValueError('Сфера должна целиком помещаться в изображении')
    # Множители освещения описывают расстояние и углы для каждого источника.
    factors = old.geometric_factors(scene, points, normals)
    factors[~mask] = 0.0  # За пределами сферы свет не должен попасть в изображение.

    # image_1: исходный спектральный расчёт ЛР3.
    spectral_1, xyz_1, rgb_1 = old.render_spectral(factors, original_spd, original_kd, cmf)
    del spectral_1  # Большой массив H×W×41 больше не нужен после получения XYZ.
    # image_2: исходный RGB-маршрут ЛР3 без спектра в каждом пикселе.
    xyz_2, rgb_2 = old.render_rgb_scene(
        factors, original_spd, old.d65_reflectance_rgb(original_kd, cmf), cmf)
    # image_A: восстановленные спектры дают 41-канальный массив пикселей ЛР4.
    spectral_a, xyz_a, rgb_a = old.render_spectral(
        factors, reconstructed_spd, reconstructed_kd, cmf)
    del spectral_a  # Для дальнейшей оценки достаточно полученных XYZ и RGB.
    # D65 служит экранной белой точкой для согласованного показа линейного CIE RGB.
    white_rgb = old.xyz_to_rgb(old.spectra_to_xyz(old.D65, cmf))
    # Каждое изображение независимо нормируется на максимум и переводится в 0..255.
    images = [old.to_monitor_rgb(rgb, mask, white_rgb)[0] for rgb in (rgb_1, rgb_2, rgb_a)]
    # Яркости Y в трёх заданных точках считаются в абсолютных единицах до нормировки.
    points_metrics = surface_metrics(scene, original_spd, reconstructed_spd,
                                     original_kd, reconstructed_kd,
                                     old.d65_reflectance_rgb(original_kd, cmf), cmf)
    # Изображения сравниваются только по пикселям сферы, без чёрного фона.
    a = images[2][mask].astype(float) / 255
    differences = [np.abs(a - image[mask].astype(float) / 255) for image in images[:2]]
    # Ошибка XYZ показывает, насколько хорошо найденный спектр сохраняет входной RGB.
    target_xyz = rgb_to_xyz_exact(input_rgb)
    restored_xyz = old.spectra_to_xyz(reconstructed_spd, cmf)
    # Метрики попадут в JSON и в строку состояния приложения.
    metrics = {
        'input_source_rgb_linear_CIE': input_rgb.tolist(),  # Абсолютные RGB двух источников.
        'input_reflectance_rgb_D65': kd_rgb.tolist(),  # Введённое отражение поверхности.
        # Относительная невязка XYZ для каждого восстановленного источника.
        'source_xyz_relative_error': (np.linalg.norm(restored_xyz - target_xyz, axis=1) /
                                      np.maximum(np.linalg.norm(target_xyz, axis=1), 1e-12)).tolist(),
        # RMSE сравнивает форму восстановленных спектров с эталоном ЛР3.
        'spectral_RMSE_sources': np.sqrt(np.mean((reconstructed_spd - original_spd) ** 2, axis=1)).tolist(),
        'reflectance_spectral_RMSE': float(np.sqrt(np.mean((reconstructed_kd - original_kd) ** 2))),
        # Средние различия трёхканальных мониторных изображений в шкале 0..1.
        'mean_abs_image_A_vs_1': float(differences[0].mean()),
        'mean_abs_image_A_vs_2': float(differences[1].mean()),
        # Экстремумы Y вычисляются до перехода к uint8, отдельно для трёх маршрутов.
        'Y_min_image_A': float(xyz_a[..., 1][mask].min()),
        'Y_max_image_A': float(xyz_a[..., 1][mask].max()),
        'Y_min_image_1': float(xyz_1[..., 1][mask].min()),
        'Y_max_image_1': float(xyz_1[..., 1][mask].max()),
        'Y_min_image_2': float(xyz_2[..., 1][mask].min()),
        'Y_max_image_2': float(xyz_2[..., 1][mask].max()),
        'points': points_metrics,  # Яркость в трёх контрольных точках.
    }
    # Один объект результата связывает изображения, спектры, сцену и метрики.
    return dict(scene=scene, variant=variant, images=images, original_spd=original_spd,
                reconstructed_spd=reconstructed_spd, original_kd=original_kd,
                reconstructed_kd=reconstructed_kd, metrics=metrics)


def save_result(result: dict, output: Path, cmf_source: str) -> None:
    """Сохранить текущий расчёт: изображения, спектры, яркости, параметры."""
    output.mkdir(parents=True, exist_ok=True)  # Создаём папку, если её ещё нет.
    variant = result['variant']  # white/colored входит в имена файлов.
    images = result['images']  # Порядок: image_1, image_2, image_A.
    # Раздельные файлы позволяют сохранить оба варианта без перезаписи.
    for tag, image in zip(('image_1', 'image_2', 'image_A'), images):
        old.save_rgb(output / f'{variant}_{tag}.png', image)
    # Общее имя image_A.png удобно, если требуется приложить один текущий результат.
    old.save_rgb(output / 'image_A.png', images[2])
    # Дополнительная картинка помещает три маршрута рядом.
    plot_comparison(output / f'comparison_{variant}.png', images, variant)

    rows = []  # Строки CSV: исходное и восстановленное значение для каждой λ.
    for j, wavelength in enumerate(old.WAVELENGTHS.astype(int)):
        # Две строки для источников L1 и L2 на одной длине волны.
        for k in range(2):
            rows.append(dict(object=f'source_{k+1}', wavelength_nm=wavelength,
                             original=float(result['original_spd'][k, j]),
                             reconstructed=float(result['reconstructed_spd'][k, j])))
        # Третья строка — коэффициент отражения сферы на той же λ.
        rows.append(dict(object='Kd', wavelength_nm=wavelength,
                         original=float(result['original_kd'][j]),
                         reconstructed=float(result['reconstructed_kd'][j])))
    # utf-8-sig помогает Excel правильно открыть русские поля и имена столбцов.
    with (output / f'spectrum_comparison_{variant}.csv').open('w', newline='', encoding='utf-8-sig') as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)
    # Отдельный CSV содержит координаты и Y трёх контрольных точек.
    with (output / f'brightness_points_{variant}.csv').open('w', newline='', encoding='utf-8-sig') as stream:
        writer = csv.DictWriter(stream, fieldnames=result['metrics']['points'][0].keys())
        writer.writeheader()
        writer.writerows(result['metrics']['points'])

    # Строим три спектральных графика: L1, L2, отражение Kd.
    fig, axes = plt.subplots(1, 3, figsize=(13, 3.8), constrained_layout=True)
    for k in range(2):
        axes[k].plot(old.WAVELENGTHS, result['original_spd'][k], label='ЛР3')
        axes[k].plot(old.WAVELENGTHS, result['reconstructed_spd'][k], '--', label='ЛР4')
        axes[k].set_title(f'Источник {k+1}')
        axes[k].set_ylabel('Вт/(ср·нм)')
    axes[2].plot(old.WAVELENGTHS, result['original_kd'], label='ЛР3')
    axes[2].plot(old.WAVELENGTHS, result['reconstructed_kd'], '--', label='ЛР4')
    axes[2].set_title('Отражение Kd')
    for ax in axes:
        ax.set_xlabel('Длина волны, нм')
        ax.grid(alpha=.25)
        ax.legend()
    fig.savefig(output / f'spectrum_comparison_{variant}.png', dpi=160)
    plt.close(fig)  # После экспорта рисунок не нужен в памяти.

    scene = result['scene']  # Сохраняем введённые параметры вместе с метриками.
    payload = {
        'cmf_source': cmf_source, 'variant': variant,  # По JSON видно, точный ли был XLS.
        'scene': {
            'screen_mm': [scene.screen_width_mm, scene.screen_height_mm],
            'resolution_px': [scene.width_px, scene.height_px],
            'observer_mm': scene.observer.tolist(),
            'screen_center_mm': scene.screen_center.tolist(),
            'sphere_center_mm': scene.sphere_center.tolist(),
            'sphere_radius_mm': scene.sphere_radius_mm,
            'lights_mm': [position.tolist() for position in scene.light_positions],
            'intensities_W_sr': scene.light_intensities,
        }, 'metrics': result['metrics']}
    # ensure_ascii=False оставляет русские символы читаемыми в JSON.
    (output / f'metrics_{variant}.json').write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')


def save_combined_results(results: dict[str, dict], output: Path,
                          cmf: np.ndarray, cmf_source: str) -> None:
    """Сохранить общие таблицы и график обеих сцен для отчёта ЛР4."""
    spectra_rows = []
    point_rows = []
    for variant, result in results.items():
        point_rows.extend({'variant': variant, **row} for row in result['metrics']['points'])
        for j, wavelength in enumerate(old.WAVELENGTHS.astype(int)):
            for source_index in range(2):
                spectra_rows.append({
                    'variant': variant, 'object': f'source_{source_index + 1}',
                    'wavelength_nm': wavelength,
                    'original': float(result['original_spd'][source_index, j]),
                    'reconstructed': float(result['reconstructed_spd'][source_index, j]),
                })
    # Отражение одинаково для белой и цветной сцен, поэтому добавляем его один раз.
    white = results['white']
    for j, wavelength in enumerate(old.WAVELENGTHS.astype(int)):
        spectra_rows.append({
            'variant': 'both', 'object': 'Kd', 'wavelength_nm': wavelength,
            'original': float(white['original_kd'][j]),
            'reconstructed': float(white['reconstructed_kd'][j]),
        })
    for filename, rows in (('spectrum_comparison.csv', spectra_rows),
                           ('brightness_points.csv', point_rows)):
        with (output / filename).open('w', newline='', encoding='utf-8-sig') as stream:
            writer = csv.DictWriter(stream, fieldnames=rows[0].keys())
            writer.writeheader()
            writer.writerows(rows)

    fig, axes = plt.subplots(3, 2, figsize=(12, 10), constrained_layout=True)
    for row, variant in enumerate(('white', 'colored')):
        result = results[variant]
        for source_index in range(2):
            ax = axes[row, source_index]
            ax.plot(old.WAVELENGTHS, result['original_spd'][source_index], label='ЛР3')
            ax.plot(old.WAVELENGTHS, result['reconstructed_spd'][source_index], '--', label='ЛР4')
            ax.set_title(f'{"Белые" if row == 0 else "Цветные"}: источник {source_index + 1}')
            ax.set_xlabel('Длина волны, нм')
            ax.set_ylabel('Вт/(ср·нм)')
            ax.grid(alpha=.25)
            ax.legend()
    axes[2, 0].plot(old.WAVELENGTHS, white['original_kd'], label='ЛР3')
    axes[2, 0].plot(old.WAVELENGTHS, white['reconstructed_kd'], '--', label='ЛР4')
    axes[2, 0].set(title='Гауссово отражение сферы', xlabel='Длина волны, нм',
                   ylabel='Kd', ylim=(0.75, 0.95))
    axes[2, 0].grid(alpha=.25)
    axes[2, 0].legend()
    axes[2, 1].axis('off')
    axes[2, 1].text(.05, .7, 'Один цвет RGB не определяет\nединственный спектр.',
                    fontsize=15, transform=axes[2, 1].transAxes)
    fig.savefig(output / 'spectrum_comparison.png', dpi=165)
    plt.close(fig)

    scene = white['scene']
    payload = {
        'cmf_source': cmf_source,
        'scene': {
            'screen_mm': [scene.screen_width_mm, scene.screen_height_mm],
            'resolution_px': [scene.width_px, scene.height_px],
            'observer_mm': scene.observer.tolist(),
            'sphere_center_mm': scene.sphere_center.tolist(),
            'sphere_radius_mm': scene.sphere_radius_mm,
            'lights_mm': [position.tolist() for position in scene.light_positions],
            'intensities_W_sr': scene.light_intensities,
        },
        'reflectance_rgb_D65': old.d65_reflectance_rgb(white['original_kd'], cmf).tolist(),
        'variants': {variant: result['metrics'] for variant, result in results.items()},
    }
    (output / 'metrics.json').write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                                          encoding='utf-8')
    # Основной image_A по условию сравнения белых источников — белый пресет.
    old.save_rgb(output / 'image_A.png', white['images'][2])


def launch_app(cmf: np.ndarray, cmf_source: str, output: Path) -> None:
    """Создать окно: поля ввода слева, изображения и графики справа."""
    import tkinter as tk  # Основные объекты и строковые переменные окна.
    from tkinter import filedialog, messagebox, ttk  # Диалоги, сообщения и виджеты.
    from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg  # График внутри Tk.
    from matplotlib.figure import Figure  # Фигура без отдельного окна pyplot.

    # Корневое окно задаёт заголовок и минимальный удобный размер интерфейса.
    root = tk.Tk()
    root.title('ЛР4 — построение спектра по цвету')
    root.geometry('1600x920')
    root.minsize(1250, 760)
    current_cmf = {'data': cmf, 'source': cmf_source}  # Таблицу можно сменить через кнопку.
    result_state: dict[str, dict | None] = {'result': None}  # Последний успешный расчёт.
    defaults = old.make_scene()  # Начальные числа в полях взяты из ЛР3.
    # Словарь связывает внутренние ключи полей с параметрами объекта Scene.
    initial = {
        'screen_w': defaults.screen_width_mm, 'screen_h': defaults.screen_height_mm,
        'width_px': defaults.width_px, 'height_px': defaults.height_px,
        'observer_z': defaults.observer[2], 'screen_z': defaults.screen_center[2],
        'sphere_x': defaults.sphere_center[0], 'sphere_y': defaults.sphere_center[1],
        'sphere_z': defaults.sphere_center[2], 'radius': defaults.sphere_radius_mm,
    }
    # Добавляем координаты и мощность обоих источников в тот же словарь.
    for k in (1, 2):
        for axis, value in zip('xyz', defaults.light_positions[k-1]):
            initial[f'l{k}_{axis}'] = value
        initial[f'i{k}'] = defaults.light_intensities[k-1]

    # Основной контейнер делится на панель управления и область графиков.
    body = ttk.Frame(root, padding=8)
    body.pack(fill='both', expand=True)
    left = ttk.Frame(body, width=430)  # Поля ввода и кнопки.
    left.pack(side='left', fill='y', padx=(0, 8))
    left.pack_propagate(False)  # Сохраняем ширину 430 независимо от содержимого.
    right = ttk.Frame(body)  # Три изображения и три спектральных графика.
    right.pack(side='left', fill='both', expand=True)
    ttk.Label(left, text='Параметры сцены', font=('Arial', 15, 'bold')).pack(anchor='w', pady=(0, 8))
    variant_var = tk.StringVar(value='Белые D65')  # Текущий пресет ЛР3.
    variant_box = ttk.Combobox(left, textvariable=variant_var, values=('Белые D65', 'Цветные'), state='readonly')
    variant_box.pack(fill='x', pady=(0, 8))
    tabs = ttk.Notebook(left)  # Параметры разделены по смыслу на три вкладки.
    tabs.pack(fill='both', expand=True)
    scene_tab, lights_tab, rgb_tab = (ttk.Frame(tabs, padding=8) for _ in range(3))
    for tab, label in ((scene_tab, 'Сцена'), (lights_tab, 'Источники'), (rgb_tab, 'Цвет RGB')):
        tabs.add(tab, text=label)

    vars_: dict[str, tk.StringVar] = {}  # Все числовые поля доступны по ключу.
    screen_entries: dict[str, ttk.Entry] = {}  # Нужны, чтобы сделать авто-поле только для чтения.

    def field(parent, row, key, label, value):
        """Добавить одну подписанную строку ввода на заданную вкладку."""
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky='w', pady=4)
        variable = tk.StringVar(value=f'{value:g}')  # Число показывается как текст.
        vars_[key] = variable  # Позже run() прочитает введённое значение.
        entry = ttk.Entry(parent, textvariable=variable, width=17)
        entry.grid(row=row, column=1, sticky='ew', pady=4)
        parent.columnconfigure(1, weight=1)  # Поле растягивается вместе с вкладкой.
        return entry

    # Пользователь выбирает, какой один из четырёх параметров вычислять.
    # Выбранное поле станет доступным только для чтения; остальные три редактируются.
    auto_name = tk.StringVar(value='Hres')
    ttk.Label(scene_tab, text='Вычислять автоматически').grid(row=0, column=0, sticky='w', pady=(0, 4))
    auto_box = ttk.Combobox(scene_tab, textvariable=auto_name,
                            values=tuple(SCREEN_NAMES.values()), state='readonly', width=14)
    auto_box.grid(row=0, column=1, sticky='ew', pady=(0, 4))
    auto_message = tk.StringVar()
    ttk.Label(scene_tab, textvariable=auto_message, wraplength=350).grid(
        row=1, column=0, columnspan=2, sticky='w', pady=(0, 5))

    # У каждого пункта есть машинный ключ и понятная пользователю подпись.
    scene_fields = (
        ('screen_w', 'Ширина экрана W, мм'), ('screen_h', 'Высота экрана H, мм'),
        ('width_px', 'Разрешение Wres, пикс.'), ('height_px', 'Разрешение Hres, пикс.'),
        ('observer_z', 'Наблюдатель zO, мм'), ('screen_z', 'Плоскость экрана z, мм'),
        ('sphere_x', 'Центр сферы xC, мм'), ('sphere_y', 'Центр сферы yC, мм'),
        ('sphere_z', 'Центр сферы zC, мм'), ('radius', 'Радиус сферы, мм'),
    )
    # Формируем вкладку с геометрией сцены.
    for row, (key, label) in enumerate(scene_fields, start=2):
        entry = field(scene_tab, row, key, label, initial[key])
        if key in SCREEN_KEYS:
            screen_entries[key] = entry
    row = 0  # На вкладке источников нумерация строк начинается заново.
    for k in (1, 2):
        # Три координаты и сила излучения для каждого L_i.
        for axis in 'xyz':
            key = f'l{k}_{axis}'
            field(lights_tab, row, key, f'L{k}: {axis}, мм', initial[key])
            row += 1
        key = f'i{k}'
        field(lights_tab, row, key, f'L{k}: I0, Вт/ср', initial[key])
        row += 1
    # Отрицательная компонента CIE RGB допустима для некоторых физических цветов.
    ttk.Label(rgb_tab, text='Линейный CIE RGB на 1 Вт/ср; возможны отрицательные компоненты.',
              wraplength=350).grid(row=0, column=0, columnspan=2, sticky='w', pady=(0, 8))
    rgb_keys = []  # Список ключей цветовых полей, созданных ниже.
    row = 1
    for k in (1, 2):
        # Шесть значений RGB двух источников.
        for channel in 'rgb':
            key = f's{k}_{channel}'
            field(rgb_tab, row, key, f'L{k}: {channel.upper()} / (Вт/ср)', 0.)
            rgb_keys.append(key)
            row += 1
    # Ещё три значения задают коэффициент отражения сферы при D65.
    for channel in 'rgb':
        key = f'kd_{channel}'
        field(rgb_tab, row, key, f'Kd, {channel.upper()} (D65)', 0.)
        rgb_keys.append(key)
        row += 1
    ttk.Label(rgb_tab, text='RGB ЛР4 можно менять независимо от спектров ЛР3. '
              'Изображения 1 и 2 остаются эталоном выбранного варианта.',
              wraplength=350).grid(row=row, column=0, columnspan=2, sticky='w', pady=10)

    cmf_label = tk.StringVar(value=f'CIE: {cmf_source}')  # Видно, точный XLS или аппроксимация.
    ttk.Label(left, textvariable=cmf_label, wraplength=410).pack(fill='x', pady=(6, 2))
    output_var = tk.StringVar(value=str(output))  # Папка, куда попадут PNG/CSV/JSON.
    ttk.Label(left, text='Папка результатов').pack(anchor='w')
    ttk.Entry(left, textvariable=output_var).pack(fill='x', pady=(0, 6))

    # Первая строка Matplotlib содержит изображения, вторая — спектрограммы.
    figure = Figure(figsize=(11, 7.5), dpi=100)
    axes = figure.subplots(2, 3, gridspec_kw={'height_ratios': [1.15, 1]})
    figure.subplots_adjust(left=.06, right=.98, top=.91, bottom=.09, wspace=.28, hspace=.37)
    canvas = FigureCanvasTkAgg(figure, master=right)  # Встраиваем рисунок в Tk.
    canvas.get_tk_widget().pack(fill='both', expand=True)
    status = tk.StringVar(value='Введите параметры и нажмите «Рассчитать».')
    ttk.Label(right, textvariable=status, wraplength=1000).pack(fill='x', pady=6)

    def set_preset(_event=None):
        """Подставить RGB из выбранной эталонной сцены ЛР3."""
        variant = 'white' if variant_var.get() == 'Белые D65' else 'colored'
        unit_rgb = preset_rgb_per_watt(current_cmf['data'], variant)
        # Заполняем RGB L1 и L2, сохраняя достаточно цифр для оптимизатора.
        for k in (1, 2):
            for j, channel in enumerate('rgb'):
                vars_[f's{k}_{channel}'].set(f'{unit_rgb[k-1, j]:.9g}')
        # RGB поверхности берём из спектрального отражения ЛР3 под D65.
        kd = old.d65_reflectance_rgb(old.make_reflectance(), current_cmf['data'])
        for j, channel in enumerate('rgb'):
            vars_[f'kd_{channel}'].set(f'{kd[j]:.9g}')

    def mark_dirty(*_args):
        """После изменения поля запретить сохранение уже устаревшего результата."""
        result_state['result'] = None
        save_button.configure(state='disabled')

    def automatic_key() -> str:
        """Перевести надпись W/H/Wres/Hres во внутренний ключ словаря."""
        return next(key for key, name in SCREEN_NAMES.items() if name == auto_name.get())

    def read_screen_inputs() -> dict[str, float]:
        """Прочитать только три редактируемых параметра экрана."""
        automatic = automatic_key()
        values = {}
        for key in SCREEN_KEYS:
            if key != automatic:
                try:
                    values[key] = float(vars_[key].get().replace(',', '.'))
                except ValueError as error:
                    raise ValueError(f'{SCREEN_NAMES[key]}: введите число') from error
        return values

    updating_auto = {'active': False}  # Защита от повторного вызова при записи в StringVar.

    def refresh_auto(*_args):
        """Обновить авто-поле после выбора в списке или записи в StringVar.

        trace_add передаёт три аргумента (имя, индекс, действие), а bind —
        один объект события; оба вызова здесь обрабатываются одинаково.
        """
        if updating_auto['active']:
            return
        updating_auto['active'] = True
        try:
            automatic = automatic_key()
            for key, entry in screen_entries.items():
                entry.configure(state='readonly' if key == automatic else 'normal')
            try:
                completed = complete_screen_values(read_screen_inputs(), automatic)
                value = completed[automatic]
                display = f'{int(value)}' if automatic.endswith('_px') else f'{value:.10g}'
                vars_[automatic].set(display)
                auto_message.set(f'{SCREEN_NAMES[automatic]} = {display}; W/Wres = H/Hres')
            except ValueError as error:
                vars_[automatic].set('')
                auto_message.set(str(error))
        finally:
            updating_auto['active'] = False

    def draw(result):
        """Обновить шесть панелей по данным последнего расчёта."""
        # Старые линии и изображения убираются перед новой отрисовкой.
        for ax in axes.flat:
            ax.clear()
        # Верхний ряд: оригинальный спектр ЛР3, его RGB-вариант, результат ЛР4.
        for k, (image, title) in enumerate(zip(result['images'],
                ('image_1: спектр ЛР3', 'image_2: RGB ЛР3', 'image_A: из RGB ЛР4'))):
            axes[0, k].imshow(image)
            axes[0, k].set_title(title, fontsize=10)
            axes[0, k].axis('off')
        # Нижний ряд: сплошная линия — ЛР3, пунктир — восстановление ЛР4.
        for k in (0, 1):
            axes[1, k].plot(old.WAVELENGTHS, result['original_spd'][k], label='ЛР3')
            axes[1, k].plot(old.WAVELENGTHS, result['reconstructed_spd'][k], '--', label='ЛР4')
            axes[1, k].set_title(f'Источник {k+1}', fontsize=10)
        axes[1, 2].plot(old.WAVELENGTHS, result['original_kd'], label='ЛР3')
        axes[1, 2].plot(old.WAVELENGTHS, result['reconstructed_kd'], '--', label='ЛР4')
        axes[1, 2].set_title('Отражение Kd', fontsize=10)
        # Сетка, единицы оси λ и легенда одинаковы для всех трёх спектров.
        for ax in axes[1]:
            ax.grid(alpha=.25)
            ax.set_xlabel('нм')
            ax.legend(fontsize=8)
        figure.suptitle('Сравнение исходной спектральной сцены ЛР3 и результата ЛР4')
        canvas.draw_idle()  # Просим Tk обновить фигуру после возврата в цикл событий.

    def run(_event=None):
        """Прочитать поля, выполнить расчёт и показать новый результат."""
        try:
            status.set('Расчёт...')
            root.update_idletasks()  # Сначала показываем сообщение о начале расчёта.
            # Сначала дополняем выбранный четвёртый параметр экрана по трём введённым.
            screen_values = complete_screen_values(read_screen_inputs(), automatic_key())
            # Пользователь может вводить десятичную запятую; заменяем её точкой.
            values = {key: float(variable.get().replace(',', '.'))
                      for key, variable in vars_.items() if key in initial and key not in SCREEN_KEYS}
            values.update(screen_values)
            scene = scene_from_values(values)  # Проверка диапазонов и сборка Scene.
            # Цветовые поля читаем отдельно: два RGB источников и один RGB отражения.
            unit_rgb = np.array([[float(vars_[f's{k}_{ch}'].get().replace(',', '.'))
                                  for ch in 'rgb'] for k in (1, 2)])
            kd = np.array([float(vars_[f'kd_{ch}'].get().replace(',', '.')) for ch in 'rgb'])
            variant = 'white' if variant_var.get() == 'Белые D65' else 'colored'
            result = calculate(scene, current_cmf['data'], variant, unit_rgb, kd)
            result_state['result'] = result  # Сохранить можно именно этот расчёт.
            draw(result)  # Изменяем верхние изображения и нижние графики.
            metrics = result['metrics']
            # Y — абсолютная яркость; |A−1| и |A−2| — средние различия экранных RGB.
            status.set(f"Y_A: {metrics['Y_min_image_A']:.6g}…{metrics['Y_max_image_A']:.6g}; "
                       f"|A−1|: {metrics['mean_abs_image_A_vs_1']:.5f}; "
                       f"|A−2|: {metrics['mean_abs_image_A_vs_2']:.5f}. "
                       'Данные рассчитаны; можно сохранить.')
            save_button.configure(state='normal')  # Теперь данные актуальны.
        except Exception as error:
            # Неверный ввод или невозможность восстановления показываются пользователю.
            result_state['result'] = None
            save_button.configure(state='disabled')
            status.set(f'Ошибка: {error}')
            messagebox.showerror('Ошибка расчёта', str(error))

    def save(_event=None):
        """Записать на диск тот результат, который сейчас показан в окне."""
        result = result_state['result']
        if result is None:
            return
        try:
            target = Path(output_var.get()).expanduser()  # Поддерживаем ~ в пути.
            save_result(result, target, current_cmf['source'])
            status.set(f'Сохранено в {target.resolve()}')
        except Exception as error:
            messagebox.showerror('Ошибка сохранения', str(error))

    def choose_cmf():
        """Выбрать точную таблицу XLS вместо таблицы по умолчанию."""
        filename = filedialog.askopenfilename(title='Таблица CIE 1931',
            filetypes=[('Excel 97-2003', '*.xls'), ('Все файлы', '*.*')])
        if filename:
            try:
                data, source = load_cmf(Path(filename))
                current_cmf.update(data=data, source=source)  # Следующий расчёт возьмёт новый CMF.
                cmf_label.set(f'CIE: {source}')
                set_preset()  # Пресет RGB тоже зависит от функций CIE.
                mark_dirty()  # Старый результат был посчитан с другой таблицей.
            except Exception as error:
                messagebox.showerror('Ошибка таблицы CIE', str(error))

    # Кнопки используют функции-обработчики, определённые выше.
    buttons = ttk.Frame(left)
    buttons.pack(fill='x', pady=8)
    ttk.Button(buttons, text='Рассчитать', command=run).pack(side='left', padx=(0, 6))
    save_button = ttk.Button(buttons, text='Сохранить', command=save, state='disabled')
    save_button.pack(side='left', padx=(0, 6))
    ttk.Button(buttons, text='Открыть CIE XLS', command=choose_cmf).pack(side='left')
    # Любое редактирование числа сбрасывает разрешение на сохранение старого расчёта.
    for variable in vars_.values():
        variable.trace_add('write', mark_dirty)
    # Три редактируемых параметра сразу пересчитывают выбранный четвёртый.
    for key in SCREEN_KEYS:
        vars_[key].trace_add('write', refresh_auto)
    auto_box.bind('<<ComboboxSelected>>', refresh_auto)
    variant_box.bind('<<ComboboxSelected>>', set_preset)  # Смена белого/цветного пресета.
    refresh_auto()  # Начальное Hres рассчитывается из W, H и Wres.
    set_preset()  # Заполняем начальные RGB сразу после создания полей.
    root.after(100, run)  # Первый расчёт запускаем после появления окна.
    root.mainloop()  # Tk обрабатывает действия пользователя до закрытия приложения.


def main() -> None:
    """Разобрать параметры запуска и выбрать режим: окно или пакетный расчёт."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cie', type=Path, help='Таблица CIE_XYZ_1931_10nm.xls')
    parser.add_argument('--output', type=Path, default=Path(__file__).with_name('results'))
    parser.add_argument('--no-gui', action='store_true', help='Расчёт обеих сцен без окна')
    args = parser.parse_args()  # Фактические аргументы командной строки.
    cmf, source = load_cmf(args.cie)  # 41×3 значений CIE и описание источника.
    if args.no_gui:
        # Без окна рассчитываем оба пресета ЛР3 и сохраняем каждый отдельно.
        results = {}
        for variant in ('white', 'colored'):
            result = calculate(old.make_scene(), cmf, variant,
                               preset_rgb_per_watt(cmf, variant),
                               old.d65_reflectance_rgb(old.make_reflectance(), cmf))
            save_result(result, args.output, source)
            results[variant] = result
            print(f"{variant}: Y_A={result['metrics']['Y_min_image_A']:.6g}…"
                  f"{result['metrics']['Y_max_image_A']:.6g}; CIE: {source}")
        save_combined_results(results, args.output, cmf, source)
    else:
        launch_app(cmf, source, args.output)  # Обычный запуск открывает интерактивное окно.


if __name__ == '__main__':
    main()  # При импорте функций из файла приложение само не стартует.


