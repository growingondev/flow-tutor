"""차의 이동과 바리케이드 충돌."""
from dataclasses import dataclass
import math


@dataclass
class Car:
    x: float
    y: float
    vx: float = 0.0
    vy: float = 0.0
    radius: float = 1.0


@dataclass
class Barricade:
    x: float
    y: float
    radius: float = 1.5


def resolve_collision(car: Car, wall: Barricade, bounce: float = 0.6) -> bool:
    """겹쳤으면 밀어내고 법선 방향 속도를 반사한다. 부딪혔으면 True."""
    dx, dy = car.x - wall.x, car.y - wall.y
    dist = math.hypot(dx, dy)
    overlap = car.radius + wall.radius - dist
    if overlap <= 0 or dist == 0:
        return False
    nx, ny = dx / dist, dy / dist          # 바리케이드 중심 → 차 방향 법선
    car.x += nx * overlap                  # 겹친 만큼 밀어내기
    car.y += ny * overlap
    vn = car.vx * nx + car.vy * ny         # 법선 방향 속도 성분
    if vn < 0:                             # 바리케이드 쪽으로 들어오던 중이면 반사
        car.vx -= (1 + bounce) * vn * nx
        car.vy -= (1 + bounce) * vn * ny
    return True


def integrate(car: Car, ax: float, ay: float, dt: float, drag: float = 0.98) -> None:
    """가속도를 받아 속도·위치를 한 틱 진행한다."""
    car.vx = (car.vx + ax * dt) * drag
    car.vy = (car.vy + ay * dt) * drag
    car.x += car.vx * dt
    car.y += car.vy * dt
