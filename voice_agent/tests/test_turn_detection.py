from turn_detection import TurnAssembler, TurnConfig


def turns(events):
    return [event for event in events if event['kind'] == 'turn']


def test_final_is_not_turn_until_endpoint():
    a = TurnAssembler('s', 'p')
    assert a.accept_final('seg-1', 'Add Redis', 100, 0, 100, 100)[0]['kind'] == 'final_segment'
    assert a.tick(999) == []
    result = turns(a.tick(1000))
    assert len(result) == 1
    assert result[0]['text'] == 'Add Redis'
    assert result[0]['segmentIds'] == ['seg-1']
    assert a.tick(2000) == []


def test_observed_speech_end_is_separate_from_recognition_time():
    a = TurnAssembler('s', 'p')
    a.speech_started(100)
    a.speech_ended(600)
    a.accept_final('seg-1', 'Add Redis', 850, recognition_ms=850)
    turn = turns(a.tick(1750))[0]
    assert turn['startMs'] == 100
    assert turn['endMs'] == 600
    assert turn['recognitionMs'] == 850
    assert turn['speechEndObserved'] is True


def test_multiple_segments_and_incomplete_pause():
    a = TurnAssembler('s', 'p')
    a.accept_final('a', 'Move the', 100)
    assert a.tick(1000)[0]['kind'] == 'awaiting_continuation'
    assert a.tick(3000) == []
    a.accept_final('b', 'database below the API', 3100)
    result = turns(a.tick(4100))
    assert len(result) == 1
    assert result[0]['text'] == 'Move the database below the API'


def test_incomplete_fragment_expires_without_command():
    a = TurnAssembler('s', 'p')
    a.accept_final('a', 'Move the', 100)
    a.tick(1000)
    assert a.tick(4200) == [{'version': 1, 'kind': 'turn_dropped', 'sessionId': 's', 'projectId': 'p', 'sequence': 3, 'reason': 'incomplete_fragment'}]


def test_duplicate_segment_suppressed_but_identical_later_utterance_allowed():
    a = TurnAssembler('s', 'p')
    a.accept_final('a', 'Add Redis', 100)
    assert a.accept_final('a', 'Add Redis', 110) == []
    first = turns(a.tick(1000))[0]
    a.accept_final('b', 'Add Redis', 2000)
    second = turns(a.tick(3000))[0]
    assert first['text'] == second['text']
    assert first['turnId'] != second['turnId']


def test_reconnect_epoch_allows_reused_id_and_rejects_old_epoch():
    a = TurnAssembler('s', 'p')
    a.accept_final('a', 'Add Redis', 100)
    a.tick(1000)
    a.reset_stream()
    assert a.accept_final('a', 'Add Kafka', 2000, stream_epoch=0) == []
    assert a.accept_final('a', 'Add Kafka', 2000, stream_epoch=1)
    assert turns(a.tick(3000))[0]['text'] == 'Add Kafka'


def test_bounded_segments_and_closed_session():
    a = TurnAssembler('s', 'p', TurnConfig(max_segments=2))
    a.accept_final('a', 'Add', 100)
    a.accept_final('b', 'Redis', 110)
    assert a.accept_final('c', 'now', 120)[0]['reason'] == 'segment_limit'
    a.close()
    assert a.accept_final('d', 'Add Redis', 200) == []
    assert a.tick(3000) == []


def test_oversized_transcript_is_dropped_before_publication():
    a = TurnAssembler('s', 'p', TurnConfig(max_transcript_chars=100))
    assert a.accept_final('a', 'A' * 101, 100)[0]['reason'] == 'text_limit'
    assert a.tick(2000) == []


def test_interim_does_not_complete_turn():
    a = TurnAssembler('s', 'p')
    assert a.accept_interim('Add', 100)[0]['kind'] == 'interim'
    assert a.accept_interim('Add', 120) == []
    assert a.tick(2000) == []


def test_start_of_new_command_replaces_incomplete_fragment():
    a = TurnAssembler('s', 'p')
    a.accept_final('a', 'Move the', 100)
    a.tick(1000)
    a.accept_final('b', 'Add Redis', 1100)
    assert turns(a.tick(2000))[0]['text'] == 'Add Redis'
