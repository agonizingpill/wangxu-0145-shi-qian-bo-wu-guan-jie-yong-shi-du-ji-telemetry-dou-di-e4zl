-- 转厅：西厅/东厅恒湿展位、整轮逐秒实测、展柜档案、订位、签收与拼卷。
-- 所有湿度以 basis points 整数保存（1% = 100bp），中位计算不依赖读数到达次序。

-- 目标展厅：西厅恒湿 52%、东厅 60%，各两个空柜位。
CREATE TABLE transfer_halls (
    ref TEXT PRIMARY KEY CHECK(length(ref) BETWEEN 1 AND 80),
    name TEXT NOT NULL CHECK(length(name) BETWEEN 1 AND 40),
    rh_bp INTEGER NOT NULL CHECK(rh_bp BETWEEN 0 AND 10000),
    capacity INTEGER NOT NULL CHECK(capacity BETWEEN 1 AND 20),
    sort_order INTEGER NOT NULL DEFAULT 0
);

-- 整轮实测：三台借来的湿度计各测四分钟、每秒一笔，每柜 240 笔。
-- 主键按柜/轮/秒序；同一笔读数另有全局回执号。
CREATE TABLE transfer_round_readings (
    reading_ref TEXT NOT NULL UNIQUE CHECK(length(reading_ref) BETWEEN 1 AND 120),
    cabinet_ref TEXT NOT NULL CHECK(length(cabinet_ref) BETWEEN 1 AND 80),
    round_ref TEXT NOT NULL CHECK(length(round_ref) BETWEEN 1 AND 80),
    seq INTEGER NOT NULL CHECK(seq >= 0),
    observed_at INTEGER NOT NULL CHECK(observed_at BETWEEN 0 AND 4102444800),
    rh_bp INTEGER NOT NULL CHECK(rh_bp BETWEEN 0 AND 10000),
    PRIMARY KEY (cabinet_ref, round_ref, seq)
);
CREATE INDEX transfer_readings_by_cabinet
    ON transfer_round_readings(cabinet_ref, round_ref, seq);
CREATE INDEX transfer_readings_by_time
    ON transfer_round_readings(cabinet_ref, observed_at, seq);

-- 展柜档案：馆员按柜号即可查到整轮中位柜湿、预订展厅与签收后的现址。
-- 中位湿度在登记落定后物化，档案查询是主键点查，支撑 80 次连查的延迟契约。
CREATE TABLE cabinet_archives (
    cabinet_ref TEXT PRIMARY KEY CHECK(length(cabinet_ref) BETWEEN 1 AND 80),
    label TEXT NOT NULL CHECK(length(label) BETWEEN 1 AND 40),
    loan_ref TEXT CHECK(loan_ref IS NULL OR length(loan_ref) BETWEEN 1 AND 80),
    round_ref TEXT,
    reading_count INTEGER NOT NULL DEFAULT 0 CHECK(reading_count >= 0),
    median_rh_bp INTEGER CHECK(median_rh_bp IS NULL OR median_rh_bp BETWEEN 0 AND 10000),
    status TEXT NOT NULL DEFAULT 'measured'
        CHECK(status IN ('measured','booked','rearranged','signed','waiting')),
    booked_hall_ref TEXT,
    booked_slot INTEGER CHECK(booked_slot IS NULL OR booked_slot BETWEEN 1 AND 20),
    current_hall_ref TEXT,
    signoff_ref TEXT,
    signed_at INTEGER,
    wait_reason TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX cabinet_archives_booked_hall ON cabinet_archives(booked_hall_ref);
CREATE INDEX cabinet_archives_current_hall ON cabinet_archives(current_hall_ref);

-- 当前订位：一柜一行；同一厅内槽位唯一，从数据库层杜绝重复占位。
CREATE TABLE transfer_bookings (
    cabinet_ref TEXT PRIMARY KEY CHECK(length(cabinet_ref) BETWEEN 1 AND 80),
    booking_ref TEXT NOT NULL UNIQUE CHECK(length(booking_ref) BETWEEN 1 AND 80),
    hall_ref TEXT NOT NULL,
    slot_no INTEGER NOT NULL CHECK(slot_no BETWEEN 1 AND 20),
    median_rh_bp INTEGER NOT NULL CHECK(median_rh_bp BETWEEN 0 AND 10000),
    state TEXT NOT NULL DEFAULT 'reserved'
        CHECK(state IN ('reserved','moved','signed','released')),
    revision INTEGER NOT NULL DEFAULT 1 CHECK(revision >= 1),
    source TEXT NOT NULL DEFAULT 'operator' CHECK(length(source) BETWEEN 1 AND 80),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (hall_ref, slot_no),
    FOREIGN KEY (hall_ref) REFERENCES transfer_halls(ref)
);
CREATE INDEX transfer_bookings_by_hall ON transfer_bookings(hall_ref, slot_no);

-- 改厅/腾位历史：签收前允许把未签收柜移到另一兼容厅，每次移动留痕。
CREATE TABLE transfer_booking_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cabinet_ref TEXT NOT NULL,
    booking_ref TEXT NOT NULL,
    from_hall_ref TEXT,
    from_slot INTEGER,
    to_hall_ref TEXT NOT NULL,
    to_slot INTEGER NOT NULL,
    revision INTEGER NOT NULL,
    reason TEXT NOT NULL DEFAULT 'plan',
    source TEXT NOT NULL DEFAULT 'operator',
    recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX transfer_booking_history_cabinet ON transfer_booking_history(cabinet_ref, id);

-- 签收单：一柜至多一张有效签收；两名馆员并发提交或断线重试都收敛到同一单。
CREATE TABLE transfer_signoffs (
    receipt_ref TEXT PRIMARY KEY CHECK(length(receipt_ref) BETWEEN 1 AND 80),
    cabinet_ref TEXT NOT NULL UNIQUE CHECK(length(cabinet_ref) BETWEEN 1 AND 80),
    hall_ref TEXT NOT NULL,
    slot_no INTEGER NOT NULL,
    signer TEXT NOT NULL DEFAULT '馆员' CHECK(length(signer) BETWEEN 1 AND 80),
    signed_at INTEGER NOT NULL CHECK(signed_at BETWEEN 0 AND 4102444800),
    source TEXT NOT NULL DEFAULT 'operator',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (hall_ref, slot_no) REFERENCES transfer_bookings(hall_ref, slot_no)
);

-- 晚到柜等候队列：已签收柜锁位且无兼容空位时，丁柜排队等空位。
CREATE TABLE transfer_waitlist (
    cabinet_ref TEXT PRIMARY KEY CHECK(length(cabinet_ref) BETWEEN 1 AND 80),
    wanted_hall_ref TEXT,
    reason TEXT NOT NULL CHECK(length(reason) BETWEEN 1 AND 200),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    resolved_at INTEGER
);

-- 残卷拼卷：同厅两柜的整轮逐秒记录按时间/秒序拼成一卷可读序列。
CREATE TABLE merged_scrolls (
    scroll_ref TEXT PRIMARY KEY CHECK(length(scroll_ref) BETWEEN 1 AND 80),
    hall_ref TEXT NOT NULL,
    cabinet_refs TEXT NOT NULL CHECK(length(cabinet_refs) BETWEEN 2 AND 400),
    reading_count INTEGER NOT NULL CHECK(reading_count >= 0),
    median_rh_bp INTEGER,
    content_digest TEXT NOT NULL CHECK(length(content_digest) = 64),
    source TEXT NOT NULL DEFAULT 'operator',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
