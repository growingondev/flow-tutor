"""고정 틱 게임 루프: 입력 → 물리 → (다음 단계: 네트워크 동기화)."""
import math

from input_handler import read_controls
from physics import Barricade, Car, integrate, resolve_collision

TICK = 1 / 60          # 물리는 항상 1/60초 단위로 진행
ACCEL = 30.0
TURN_RATE = 2.5


def run(frames, car: Car, walls: list[Barricade]) -> None:
    """frames: (경과 시간, 눌린 키 집합) 목록. 화면 프레임이 들쭉날쭉해도 물리는 고정 틱."""
    heading = 0.0
    acc = 0.0
    for elapsed, pressed in frames:
        acc += elapsed
        controls = read_controls(pressed)
        while acc >= TICK:                     # 밀린 만큼 고정 틱으로 따라잡기
            heading += controls.steer * TURN_RATE * TICK
            ax = math.cos(heading) * controls.throttle * ACCEL
            ay = math.sin(heading) * controls.throttle * ACCEL
            integrate(car, ax, ay, TICK)
            for wall in walls:
                resolve_collision(car, wall)
            acc -= TICK
