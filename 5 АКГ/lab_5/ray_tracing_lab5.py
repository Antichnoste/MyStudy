"""ЛР5. Обратная трассировка лучей. Запуск GUI: python ray_tracing_lab5.py
Пакетный расчёт: python ray_tracing_lab5.py --no-gui

Как проследить расчёт одного пикселя:
  1. render берёт точку внутри пикселя и строит луч из камеры через неё.
  2. Mesh.intersect передаёт луч в Embree и получает ближайший треугольник.
  3. trace вычисляет свет в точке попадания. Луч к лампе проверяет тень,
     а луч в направлении зеркального отражения определяет, что видно в грани.
  4. display_image переводит рассчитанную яркость в три числа от 0 до 255.

Embree ищет пересечения, а NumPy вычисляет освещение для группы лучей. Например, массив направлений
формы (N, 3) содержит по одной тройке (dx, dy, dz) для каждого из N лучей.
"""
import argparse
import math
import queue
import threading
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image


@dataclass(frozen=True)
class Settings:
    # Расстояния заданы в метрах. У камеры меняется азимут на орбите,
    # поэтому при повороте оба предмета остаются вблизи центра кадра.
    size: int = 600
    azimuth: float = 14
    fov: float = 42
    light_x: float = -2.8
    light_y: float = 4.2
    power: float = 65       # Сила излучения вдоль оси лампы, Вт/ср.
    tint: str = "white"
    mirror: float = 0.35    # У многогранника 35 % вклада даёт зеркальный луч.
    gloss: float = 48       # Чем больше показатель Фонга, тем уже блик.
    gamma: float = 2.2
    white: float = 0.65     # Канал с такой линейной яркостью получит 255 в PNG.
    aa: int = 1             # Число лучей на пиксель равно aa * aa.


TINTS = {"white": (1, 1, 1), "warm": (1, .64, .32), "blue": (.35, .65, 1)}
# Одна таблица границ обслуживает командную строку и поля формы.
LIMITS = {"size": (500, 1000), "azimuth": (-40, 40), "fov": (30, 65),
          "light_x": (-5, 5), "light_y": (2, 7), "power": (0, 200),
          "mirror": (0, 1), "gloss": (2, 160), "gamma": (1, 3),
          "white": (.05, 5), "aa": (1, 2)}


def validate(cfg):
    for key, (low, high) in LIMITS.items():
        value = getattr(cfg, key)
        if not low <= value <= high:
            raise ValueError(f"{key}: допустимый диапазон {low} … {high}")
    if cfg.tint not in TINTS:
        raise ValueError("Неизвестный цвет источника")


def dot(a, b):
    # einsum суммирует произведения по индексу i: ax*bx + ay*by + az*bz.
    # Например, для пачки направлений и одной нормали получается по одному
    # числу на луч. Если оба вектора единичные, это косинус угла между ними.
    return np.einsum("...i,...i->...", a, b)


def unit(v):
    # Делим каждый вектор на его длину, сохраняя направление. keepdims
    # оставляет длины в столбце (N, 1), чтобы каждой строке достался свой
    # делитель. Нижняя граница защищает от деления на ноль.
    return v / np.maximum(np.linalg.norm(v, axis=-1, keepdims=True), 1e-15)


class Mesh:
    """Геометрия сцены и передача лучей в Embree через пакет embreex."""

    def __init__(self):
        # Импорт при создании сетки позволяет открыть --help без Embree.
        # Ошибка в GUI попадёт в окно сообщения через очередь рабочего потока.
        try:
            from embreex.rtcore_scene import EmbreeScene
            from embreex.mesh_construction import TriangleMesh
        except ImportError as exc:
            raise RuntimeError(
                'Нужен Embree. Установите: python -m pip install "embreex>=4.4.0"'
            ) from exc
        self._new_scene = EmbreeScene
        self._new_mesh = TriangleMesh
        self._scene = None
        self._geometry = None
        self.vertices = []
        self.normals = []
        self.materials = []

    def triangle(self, a, b, c, material):
        # Для каждой грани храним три вершины, единичную нормаль и материал.
        # Порядок записей совпадает во всех трёх списках. Номер primID,
        # который вернёт Embree, будет индексом в этих списках.
        vertices = np.asarray([a, b, c], dtype=np.float32)
        a, b, c = vertices.astype(float)
        normal = np.cross(b - a, c - a)
        if np.linalg.norm(normal) <= 1e-15:
            raise ValueError("Вырожденный треугольник с нулевой площадью")
        self.vertices.append(vertices)
        self.normals.append(unit(normal))
        self.materials.append(material)
        # После добавления грани ускоряющую структуру надо построить заново.
        # До следующего запроса пересечения продолжаем собирать геометрию.
        self._scene = None
        self._geometry = None

    def quad(self, a, b, c, d, material):
        # Диагональ AC разбивает четырёхугольник на два треугольника.
        self.triangle(a, b, c, material)
        self.triangle(a, c, d, material)

    def intersect(self, origin, direction, limit=np.inf):
        # Луч имеет вид P(t)=origin+t*direction. В программе направления
        # единичные, поэтому t означает расстояние в метрах. Результат —
        # массив расстояний и массив номеров граней; -1 обозначает промах.
        count = len(direction)
        best = np.broadcast_to(limit, (count,)).copy().astype(float)
        index = np.full(count, -1, dtype=np.int32)
        if count == 0 or not self.vertices:
            return best, index

        if self._scene is None:
            # Все 80 треугольников передаём одним объектом TriangleMesh.
            # Массив имеет форму (число граней, 3 вершины, 3 координаты).
            # Embree строит BVH — дерево ограничивающих объёмов, позволяющее
            # быстро пропускать группы треугольников, лежащие вне луча.
            # Первый run завершит подготовку сцены; следующие запросы
            # используют её для первичных, теневых и отражённых лучей.
            self._scene = self._new_scene()
            self._geometry = self._new_mesh(
                self._scene, np.ascontiguousarray(self.vertices, dtype=np.float32)
            )

        # embreex принимает непрерывные массивы float32 формы (N, 3).
        # Для камеры начало общее: broadcast_to повторяет его для всех лучей.
        origins = np.broadcast_to(origin, (count, 3))
        # В обёртке tnear=0. Сдвигаем начало вдоль луча на epsilon, чтобы
        # исключить попадание в собственную поверхность при t около нуля.
        # Предел тоже уменьшаем: конец теневого отрезка остаётся у лампы.
        epsilon = 1e-6
        active = best > epsilon
        if not active.any():
            return best, index
        directions = np.ascontiguousarray(direction[active], dtype=np.float32)
        starts = np.ascontiguousarray(
            origins[active] + epsilon * direction[active], dtype=np.float32
        )
        far = np.ascontiguousarray(best[active] - epsilon, dtype=np.float32)
        # dists задаёт максимальную длину каждого луча. output=True просит
        # вернуть и primID, и tfar за один проход. tfar — расстояние от
        # сдвинутого начала до ближайшей грани; primID=-1 означает промах.
        result = self._scene.run(starts, directions, dists=far, output=True)
        distance = result["tfar"].astype(float) + epsilon
        face = result["primID"]
        positions = np.flatnonzero(active)
        hit = (face >= 0) & (distance < best[positions])
        positions = positions[hit]
        best[positions] = distance[hit]
        index[positions] = face[hit]
        return best, index


def build_scene():
    # Последний аргумент triangle и quad — номер материала. В trace по нему
    # выбирается строка таблицы цветов: 0 — пол, 1 — стена, 2 — куб, 3 — камень.
    m = Mesh()
    # Пол и задняя стенка состоят из двух треугольников каждый.
    m.quad((-9, 0, 7), (9, 0, 7), (9, 0, -4), (-9, 0, -4), 0)
    m.quad((-9, 0, -4), (9, 0, -4), (9, 8, -4), (-9, 8, -4), 1)
    # Квадратные основания куба повёрнуты вокруг вертикальной оси Y.
    base = np.array([[-.7, 0, -.7], [.7, 0, -.7], [.7, 0, .7], [-.7, 0, .7]])
    angle = math.radians(18)
    c, s = math.cos(angle), math.sin(angle)
    bottom = base @ np.array([[c, 0, s], [0, 1, 0], [-s, 0, c]]) + [-1.05, 0, 0]
    top = bottom + [0, 1.4, 0]
    m.quad(*top, 2)
    m.quad(*bottom, 2)
    for i in range(4):
        j = (i + 1) % 4
        m.quad(bottom[i], bottom[j], top[j], top[i], 2)
    # Усечённые кольца образуют многогранник. Нормаль постоянна внутри
    # каждой грани, поэтому блик подчёркивает форму огранки.
    rings = []
    for y, radius in [(0, .46), (.65, .98), (1.5, .78), (1.85, .43)]:
        angles = np.arange(8) * np.pi / 4 + .18
        rings.append(np.column_stack((1.05 + radius * np.cos(angles),
                                      np.full(8, y), radius * np.sin(angles))))
    for i in range(8):
        # После вершины 7 снова идёт 0: так замыкается каждое кольцо.
        # Между соседними кольцами строим стенки, а от центра крайних
        # колец к их рёбрам проводим треугольники дна и крышки.
        j = (i + 1) % 8
        for lower, upper in zip(rings, rings[1:]):
            m.quad(lower[i], lower[j], upper[j], upper[i], 3)
        for ring in (rings[0], rings[-1]):
            m.triangle(ring.mean(axis=0), ring[i], ring[j], 3)
    return m


def trace(mesh, origin, direction, cfg, secondary=True):
    # Чёрный фон означает нулевой входящий радианс при промахе.
    rgb = np.zeros((len(direction), 3))
    dist, face = mesh.intersect(origin, direction)
    hit = face >= 0
    if not hit.any():
        return rgb
    d = direction[hit]
    # Дальше работаем только с попаданиями. dist[hit, None] превращает
    # расстояния в столбец: каждая тройка d умножается на своё расстояние.
    # В конце запишем полученные цвета на исходные позиции по той же маске hit.
    p = (origin if origin.ndim == 1 else origin[hit]) + d * dist[hit, None]
    normals = np.asarray(mesh.normals)
    n = normals[face[hit]]
    # Для непрозрачных двусторонних треугольников ориентируем нормаль
    # в полусферу наблюдателя, в том числе для вторичного луча.
    n[dot(n, d) > 0] *= -1
    mat = np.asarray(mesh.materials)[face[hit]]
    kd = np.array([[.64, .64, .64], [.29, .39, .49], [.82, .34, .09],
                   [.09, .48, .43]])[mat]
    dark = (np.floor(p[:, 0]) + np.floor(p[:, 2])) % 2 == 0
    # Целые части x и z — индексы метровой клетки пола. При переходе
    # в соседнюю клетку чётность суммы меняется, как на шахматной доске.
    kd[(mat == 0) & dark] *= .56

    lamp = np.array([cfg.light_x, cfg.light_y, 2.5])
    axis = unit(np.array([0, .5, 0]) - lamp)
    to_light = lamp - p
    r = np.linalg.norm(to_light, axis=1)
    l = unit(to_light)
    # l смотрит от поверхности к лампе, а направление излучения лампы
    # в эту точку равно -l. Поэтому у двух косинусов разные знаки при l.
    # Если поверхность отвёрнута или точка позади лампы, прямой вклад нулевой.
    incidence = np.maximum(dot(n, l), 0)
    emission = np.maximum(dot(-l, axis), 0)
    # Смещаем начало с поверхности и заново направляем луч в источник,
    # исключая ложное самозатенение и препятствия за источником.
    start = p + 1e-5 * n
    lit = (incidence > 0) & (emission > 0)
    segment = lamp - start[lit]
    _, blocker = mesh.intersect(start[lit], unit(segment), np.linalg.norm(segment, axis=1))
    # lit пока отмечает все точки с положительными косинусами. Эти же
    # позиции обновляем результатом проверки видимости: -1 означает
    # свободный путь. В тени множитель lit в формуле облучённости равен 0.
    lit[lit] = blocker < 0
    # Удвоение расстояния при тех же углах уменьшает облучённость в 4 раза.
    irradiance = cfg.power * emission * incidence * lit / (r * r)
    # Ламберт даёт постоянную BRDF kd/pi. Глянцевая добавка Фонга
    # зависит от направления наблюдения и включена только у многогранника.
    reflected_light = 2 * dot(n, l)[:, None] * n - l
    cos_alpha = np.maximum(dot(reflected_light, -d), 0)
    # -d направлен к наблюдателю. Блик максимален, когда отражённый свет
    # идёт прямо к нему (cos_alpha = 1). Возведение в степень быстро
    # ослабляет блик в соседних направлениях. Коэффициент 0.18 задаёт его вес.
    spec = (mat == 3) * .18 * (cfg.gloss + 2) / (2 * np.pi) * cos_alpha ** cfg.gloss
    local = (kd / np.pi + spec[:, None]) * irradiance[:, None] * TINTS[cfg.tint]
    # Смешиваем локальный и идеально зеркальный отклик. После одного
    # отражения путь завершается прямым освещением следующей поверхности.
    weight = (mat == 3) * cfg.mirror
    color = (1 - weight[:, None]) * local
    if secondary and np.any(weight):
        mask = weight > 0
        # dot(d, n)*n — составляющая падающего направления вдоль нормали.
        # Вычитая её дважды, меняем знак только этой составляющей:
        # угол отражения равен углу падения. Новый вызов trace с False
        # найдёт цвет отражённого предмета и завершит зеркальную ветвь.
        reflected = d[mask] - 2 * dot(d[mask], n[mask])[:, None] * n[mask]
        color[mask] += weight[mask, None] * trace(mesh, start[mask], reflected, cfg, False)
    rgb[hit] = color
    return rgb


def camera(cfg):
    # При азимуте 0 камера стоит со стороны +Z. forward направлен к центру
    # композиции. Векторные произведения строят две оси экрана под прямым
    # углом к forward: right вправо и локальный up вверх с учётом наклона.
    az = math.radians(cfg.azimuth)
    eye = np.array([6 * math.sin(az), 2.8, 6 * math.cos(az)])
    forward = unit(np.array([0, .78, 0]) - eye)
    right = unit(np.cross(forward, [0, 1, 0]))
    return eye, forward, right, np.cross(right, forward)


def render(cfg, progress=lambda percent: None):
    validate(cfg)
    mesh = build_scene()
    eye, forward, right, up = camera(cfg)
    size = cfg.size
    # На расстоянии 1 от камеры половина высоты экрана равна tan(fov/2).
    # У квадратного кадра половина ширины такая же.
    scale = math.tan(math.radians(cfg.fov / 2))
    radiance = np.zeros((size, size, 3))
    # Обрабатываем полосами, чтобы объём временных массивов был ограничен
    # даже при 1000x1000. Субпиксели лежат в центрах равных ячеек пикселя.
    for row in range(0, size, 32):
        stop = min(row + 32, size)
        y, x = np.mgrid[row:stop, :size]
        for sy in range(cfg.aa):
            for sx in range(cfg.aa):
                # При aa=1 берём смещение 0.5 по каждой оси, то есть центр.
                # При aa=2 смещения 0.25 и 0.75 дают четыре луча. Знак у v
                # учитывает, что строки изображения идут сверху вниз.
                u = (2 * (x + (sx + .5) / cfg.aa) / size - 1) * scale
                v = (1 - 2 * (y + (sy + .5) / cfg.aa) / size) * scale
                rays = unit(forward + u[..., None] * right + v[..., None] * up)
                # trace принимает список направлений (N, 3). reshape разворачивает
                # полосу в такой список, а затем собирает цвета в прежнем порядке.
                sample = trace(mesh, eye, rays.reshape(-1, 3), cfg)
                radiance[row:stop] += sample.reshape(stop - row, size, 3)
        progress(round(100 * stop / size))
    return radiance / cfg.aa ** 2


def display_image(radiance, cfg):
    # Усреднение субпикселей уже выполнено в линейных единицах.
    # Одна фиксированная точка белого сохраняет эффект изменения мощности.
    relative = np.clip(radiance / cfg.white, 0, 1)
    # Например, при gamma=2.2 относительная яркость 0.25 станет примерно
    # 0.533, то есть 136 после округления до целого значения канала PNG.
    return Image.fromarray(np.rint(255 * relative ** (1 / cfg.gamma)).astype("uint8"))


def launch_app(initial):
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk
    from PIL import ImageTk

    root = tk.Tk()
    root.title("ЛР5 · Обратная трассировка лучей")
    root.geometry("980x740")
    root.columnconfigure(1, weight=1)
    root.rowconfigure(0, weight=1)
    controls = ttk.Frame(root, padding=12)
    controls.grid(row=0, column=0, sticky="ns")
    tabs = ttk.Notebook(controls)
    tabs.pack(fill="x", pady=(0, 12))
    fields = {}
    # Ключи полей совпадают с именами в Settings. Поле Entry связано со
    # StringVar: при нажатии кнопки start читает введённый пользователем текст.
    groups = [
        ("Камера", [("size", "Сторона кадра, пикс."), ("azimuth", "Азимут, °"),
                    ("fov", "Угол обзора, °"), ("aa", "Отсчётов на ось")]),
        ("Свет", [("light_x", "Положение X, м"), ("light_y", "Высота Y, м"),
                  ("power", "Осевая сила, Вт/ср")]),
        ("Материал и вывод", [("mirror", "Доля зеркального отражения"),
                              ("gloss", "Показатель Фонга"), ("white", "Точка белого"),
                              ("gamma", "Гамма")])]
    for title, items in groups:
        page = ttk.Frame(tabs, padding=10)
        tabs.add(page, text=title)
        for row, (key, label) in enumerate(items):
            low, high = LIMITS[key]
            ttk.Label(page, text=f"{label} ({low}…{high})").grid(row=row, column=0, sticky="w")
            fields[key] = tk.StringVar(value=str(getattr(initial, key)))
            ttk.Entry(page, width=8, textvariable=fields[key]).grid(row=row, column=1, pady=4)
        if title == "Свет":
            ttk.Label(page, text="Цвет источника").grid(row=3, column=0, sticky="w")
            colors = {"Белый": "white", "Тёплый": "warm", "Синий": "blue"}
            tint = tk.StringVar(value=next(k for k, v in colors.items() if v == initial.tint))
            ttk.Combobox(page, textvariable=tint, values=list(colors), state="readonly",
                         width=8).grid(row=3, column=1)

    # Изображение хранится в полном разрешении. Canvas масштабирует только
    # предпросмотр, а кнопка сохранения записывает последний готовый кадр.
    canvas = tk.Canvas(root, bg="#20242a", highlightthickness=0)
    canvas.grid(row=0, column=1, sticky="nsew")
    current = None
    def preview(event=None):
        if current is None:
            return
        w, h = canvas.winfo_width(), canvas.winfo_height()
        side = max(1, min(w, h, current.width))
        # Сохраняем ссылку на PhotoImage в canvas.photo, иначе Python может
        # освободить объект после выхода из preview и картинка исчезнет из окна.
        canvas.photo = ImageTk.PhotoImage(current.resize((side, side), Image.Resampling.LANCZOS))
        canvas.delete("all")
        canvas.create_image(w // 2, h // 2, image=canvas.photo)
    canvas.bind("<Configure>", preview)

    def save():
        filename = filedialog.asksaveasfilename(defaultextension=".png",
                                                filetypes=[("Изображение PNG", "*.png")])
        if filename:
            try:
                current.save(filename, format="PNG")
            except OSError as exc:
                messagebox.showerror("Ошибка записи", str(exc))

    events = queue.Queue()
    status = tk.StringVar(value="Готово к расчёту")
    def start():
        try:
            # Тип берём из начальных настроек: например, size читаем как int,
            # а gamma как float. Для дробей принимаются и «2,2», и «2.2».
            params = {k: type(getattr(initial, k))(v.get().replace(",", "."))
                      for k, v in fields.items()}
            cfg = Settings(**params, tint=colors[tint.get()])
            validate(cfg)
        except ValueError as exc:
            messagebox.showerror("Проверьте параметры", str(exc))
            return
        generate.state(["disabled"])
        status.set("Расчёт кадра…")
        # Только главный поток обращается к Tk. Вычислительный поток
        # возвращает проценты, ошибку или готовый кадр через очередь.
        def work():
            try:
                linear = render(cfg, lambda p: events.put(("progress", p)))
                events.put(("image", display_image(linear, cfg)))
            except Exception as exc:
                events.put(("error", str(exc)))
        threading.Thread(target=work, daemon=True).start()
        root.after(80, poll)

    def poll():
        # after запускает эту функцию в потоке окна. Пока идёт расчёт,
        # она читает накопленные сообщения и возвращает управление Tk,
        # поэтому окно может перерисовываться между проверками очереди.
        nonlocal current
        while not events.empty():
            kind, value = events.get_nowait()
            if kind == "progress":
                status.set(f"Расчёт кадра… {value} %")
                continue
            generate.state(["!disabled"])
            if kind == "error":
                status.set("Расчёт прерван")
                messagebox.showerror("Ошибка расчёта", value)
            else:
                current = value
                preview()
                save_button.state(["!disabled"])
                status.set(f"Готово · {current.width} × {current.height} пикс.")
            return
        root.after(80, poll)

    generate = ttk.Button(controls, text="Рассчитать изображение", command=start)
    generate.pack(fill="x", pady=4)
    save_button = ttk.Button(controls, text="Сохранить PNG…", command=save, state="disabled")
    save_button.pack(fill="x", pady=4)
    ttk.Label(controls, textvariable=status).pack(anchor="w", pady=10)
    root.after(100, start)
    root.mainloop()


def main():
    parser = argparse.ArgumentParser(description="ЛР5. Трассировка лучей")
    parser.add_argument("--no-gui", action="store_true", help="рассчитать кадр без окна")
    parser.add_argument("--output", type=Path, default=Path("results_lab5/scene.png"))
    defaults = Settings()
    for key, (low, high) in LIMITS.items():
        value = getattr(defaults, key)
        parser.add_argument("--" + key.replace("_", "-"), type=type(value), default=value,
                            help=f"диапазон {low}…{high}, по умолчанию {value}")
    parser.add_argument("--tint", choices=TINTS, default=defaults.tint)
    args = parser.parse_args()
    cfg = Settings(**{key: getattr(args, key) for key in LIMITS}, tint=args.tint)
    try:
        validate(cfg)
    except ValueError as exc:
        parser.error(str(exc))
    if args.no_gui:
        try:
            linear = render(cfg)
        except RuntimeError as exc:
            parser.exit(1, f"{exc}\n")
        args.output.parent.mkdir(parents=True, exist_ok=True)
        display_image(linear, cfg).save(args.output, format="PNG")
        print(f"{args.output}: {cfg.size} × {cfg.size}, максимум RGB {linear.max():.6f}")
    else:
        launch_app(cfg)


if __name__ == "__main__":
    main()
