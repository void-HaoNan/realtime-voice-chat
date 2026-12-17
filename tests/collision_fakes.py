# -*- coding: utf-8 -*-
"""碰撞世界用例共用的零 Qt 替身（FakePoint / FakeRect / FakeSprite / FakeClock）。

2026-12-17 灵动岛退役：这些替身原本住在 ``tests/test_island_bridge.py`` 与
``tests/test_island_bridge_velocity.py``，但拖拽速度通道、静态成员支撑落定等
**通用碰撞**用例一直在用它们。岛测试删除后集中到这里，避免任何一个用例为了
一个鸭子类型 sprite 去新建一份只有几行的复制品。
"""
from __future__ import annotations


class FakePoint:
    """QPointF 的鸭子类型替身（碰撞世界按 pos.x()/pos.y() 消费）。"""

    def __init__(self, x=0.0, y=0.0):
        self._x, self._y = float(x), float(y)

    def x(self):
        return self._x

    def y(self):
        return self._y


class FakeRect:
    def __init__(self, x, y, w, h):
        self._x, self._y, self._w, self._h = float(x), float(y), float(w), float(h)

    def x(self):
        return self._x

    def y(self):
        return self._y

    def width(self):
        return self._w

    def height(self):
        return self._h


class FakeSprite:
    """碰撞世界最小协议 sprite（零 Qt，口径同 test_sprite_collision）。"""

    def __init__(self, x, y, w=60.0, h=60.0, vx=0.0, vy=0.0, collision_id="fish"):
        self.pos = FakePoint(x, y)
        self.velocity = FakePoint(vx, vy)
        self._w, self._h = float(w), float(h)
        self.scale = 1.0
        self.dragging = False
        self.interaction_state = "normal"
        self.collision_id = collision_id

    def rect(self):
        return FakeRect(self.pos.x(), self.pos.y(), self._w, self._h)

    def set_pos(self, pos):
        self.pos = FakePoint(pos.x(), pos.y())

    def set_velocity(self, velocity):
        self.velocity = FakePoint(velocity.x(), velocity.y())


class FakeClock:
    """可注入假钟（静态成员速度采样用；不 sleep 赌时序）。"""

    def __init__(self, now=1000.0):
        self.now = float(now)

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += float(seconds)
        return self.now
