import pytest

from app.orchestration.event_manager import Event, EventManager


@pytest.mark.asyncio
async def test_channel_routing_without_persistence():
    em = EventManager()
    everything, project_a, project_b = em.subscribe(), em.subscribe("a"), em.subscribe("b")
    await em.publish(Event("agent.started", "Research Agent started.", project_id="a"), persist=False)
    await em.publish(Event("system.notice", "global"), persist=False)

    assert everything.qsize() == 2
    assert project_a.qsize() == 1 and (await project_a.get())["message"] == "Research Agent started."
    assert project_b.qsize() == 0


@pytest.mark.asyncio
async def test_slow_consumer_drops_oldest():
    em = EventManager(queue_size=2)
    q = em.subscribe()
    for i in range(3):
        await em.publish(Event("e", str(i)), persist=False)
    assert [(await q.get())["message"] for _ in range(2)] == ["1", "2"]


@pytest.mark.asyncio
async def test_unsubscribe():
    em = EventManager()
    q = em.subscribe()
    em.unsubscribe(q)
    assert em.subscriber_count() == 0
