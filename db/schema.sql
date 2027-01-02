-- The demo's data model (docs/data-model.md). FOR DEMONSTRATION ONLY.
-- Three schemas: platform (the devices and what is decided about them),
-- telemetry (readings; nothing here refers to platform, so it can move out),
-- and broker (the one function EMQX may call).

CREATE SCHEMA platform;
CREATE SCHEMA telemetry;
CREATE SCHEMA broker;

-- A serial number is a level of an MQTT topic: this is what keeps '+', '#'
-- and '/' out of every rule and topic made from one.
CREATE DOMAIN platform.serial AS text
    CHECK (VALUE ~ '^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$');

-- --- Operators ---------------------------------------------------------------

CREATE TABLE platform.operator (
    name          text PRIMARY KEY CHECK (name ~ '^[a-z][a-z0-9_-]{0,31}$'),
    password_hash text NOT NULL,
    -- operate: commands, configuration, hold. release: release, shut out, let in again.
    can_operate   boolean NOT NULL DEFAULT false,
    can_release   boolean NOT NULL DEFAULT false,
    -- maintain: order an update of the software, or a restart.
    can_maintain  boolean NOT NULL DEFAULT false
);

CREATE TABLE platform.session (
    token_hash bytea PRIMARY KEY,           -- SHA-256: the token itself is only in the browser
    operator   text NOT NULL REFERENCES platform.operator ON DELETE CASCADE,
    csrf       text NOT NULL,
    expires_at timestamptz NOT NULL
);

-- --- Devices -------------------------------------------------------------------

-- A site whose devices reach the cloud through a gateway of its own (docs/site.md).
CREATE TABLE platform.site (
    name     platform.serial PRIMARY KEY,       -- the client's schema has the same letters for both
    by_store boolean NOT NULL DEFAULT true,     -- its readings come from a store there, as soon as it has one. false: one by one
    live_until timestamptz                      -- until then within a second, as somebody is looking. Passed, or NULL: not
);

CREATE TYPE platform.access AS ENUM ('limited', 'released', 'blocked');

CREATE TABLE platform.device (
    serial        platform.serial PRIMARY KEY,
    expected      boolean NOT NULL,         -- the factory told us of it; false: it just appeared
    access        platform.access NOT NULL DEFAULT 'limited',
    access_reason text NOT NULL DEFAULT 'new',
    access_at     timestamptz NOT NULL DEFAULT now(),
    -- When that was asked for: the newest word wins, also over an older one that is carried out later.
    access_asked  timestamptz NOT NULL DEFAULT now(),
    online        boolean NOT NULL DEFAULT false,
    seen_at       timestamptz,
    away_at       timestamptz,              -- since when it isn't connected. NULL: it is, or it never was
    connected_at  timestamptz,              -- when we heard of its newest connection, and of its newest registration:
    registered_at timestamptz,              -- each connection begins with one
    check_at      timestamptz,              -- its last check: does the cloud still hear it? NULL: it never sent one
    quiet_at      timestamptz,              -- when we noticed that it is quiet, and told a person (demo/quiet.py)
    health        text CHECK (health IN ('well', 'problem', 'not_working', 'silent')),     -- NULL: it never told
    -- The newest registration's: what the device is, and its build's limits.
    registration  bigint,
    config_limits jsonb,
    config_life   bigint,                   -- the storage's life its reports are numbered in
    site          platform.serial REFERENCES platform.site,     -- NULL: it comes to the cloud directly
    gateway       boolean NOT NULL DEFAULT false,       -- it speaks for the other devices of its site
    -- When a list was made that takes back its release at its site's broker: only a state from after it counts.
    unlisted_at   timestamptz,
    CHECK (NOT gateway OR site IS NOT NULL),
    CHECK (site IS NULL OR serial <> 'site')            -- the site's own messages have this name in their topic
);

CREATE TABLE platform.registration (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    serial      platform.serial NOT NULL REFERENCES platform.device,
    req         text NOT NULL,
    body        jsonb NOT NULL,
    received_at timestamptz NOT NULL DEFAULT now(),
    answer      text NOT NULL CHECK (answer IN ('stored', 'hold', 'refused')),
    answered_at timestamptz NOT NULL DEFAULT now(),
    -- We know what configuration it has on this connection: its digest was
    -- what we want, or its full report has come.
    config_known boolean NOT NULL DEFAULT false,
    via          platform.serial REFERENCES platform.device,    -- the gateway it came by. NULL: directly
    UNIQUE (serial, req)                    -- a resent registration stores nothing new
);
ALTER TABLE platform.device ADD FOREIGN KEY (registration) REFERENCES platform.registration;

CREATE TABLE platform.site_state (
    gateway     platform.serial PRIMARY KEY REFERENCES platform.device,
    list_at     timestamptz NOT NULL DEFAULT now(),     -- when we last gave it another list
    received_at timestamptz,
    body        jsonb                       -- its last state, checked against the client's schema. Its word, not a proof
);

-- Where each device of a site was, and whether it was released: a reading of a cut link comes much later, and counts by what
-- its device was then.
CREATE TABLE platform.device_time (
    serial   platform.serial NOT NULL REFERENCES platform.device,
    site     platform.serial NOT NULL REFERENCES platform.site,
    released boolean NOT NULL,
    since    timestamptz NOT NULL DEFAULT now(),
    until    timestamptz                    -- NULL: it is so now
);
CREATE INDEX device_time_by_device ON platform.device_time (serial, since DESC);
CREATE UNIQUE INDEX device_time_now ON platform.device_time (serial) WHERE until IS NULL;

CREATE FUNCTION platform.note_time() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'UPDATE' AND NEW.site IS NOT DISTINCT FROM OLD.site
            AND (NEW.access = 'released') = (OLD.access = 'released') THEN
        RETURN NULL;
    END IF;
    UPDATE platform.device_time SET until = now() WHERE serial = NEW.serial AND until IS NULL;
    IF NEW.site IS NOT NULL THEN
        INSERT INTO platform.device_time (serial, site, released) VALUES (NEW.serial, NEW.site, NEW.access = 'released');
    END IF;
    RETURN NULL;
END $$;
CREATE TRIGGER timed AFTER INSERT OR UPDATE OF site, access ON platform.device
    FOR EACH ROW EXECUTE FUNCTION platform.note_time();

-- `online` is written in several places, and away_at must follow in each.
CREATE FUNCTION platform.note_away() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    NEW.away_at := CASE WHEN NEW.online THEN NULL ELSE now() END;
    RETURN NEW;
END $$;
CREATE TRIGGER away BEFORE UPDATE OF online ON platform.device
    FOR EACH ROW WHEN (NEW.online <> OLD.online) EXECUTE FUNCTION platform.note_away();

-- --- What operators ask for ------------------------------------------------------
-- The web part only writes rows here; the worker does the work.

CREATE TYPE platform.request_kind AS ENUM ('release', 'hold', 'block', 'unblock', 'configure', 'resolve', 'move', 'readings', 'live');

CREATE TABLE platform.request (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    kind         platform.request_kind NOT NULL,
    serial       platform.serial NOT NULL REFERENCES platform.device,
    args         jsonb NOT NULL DEFAULT '{}',
    requested_by text NOT NULL REFERENCES platform.operator,
    requested_at timestamptz NOT NULL DEFAULT now(),
    state        text NOT NULL DEFAULT 'waiting' CHECK (state IN ('waiting', 'done', 'failed')),
    result       text,
    finished_at  timestamptz,
    counts       boolean NOT NULL DEFAULT false     -- against the limits on changes, which decide it: check_changes(), below
);
CREATE INDEX request_waiting ON platform.request (id) WHERE state = 'waiting';
-- For the limits. Only what counts, so that whoever asks for the same again and again doesn't slow down all others.
CREATE INDEX request_for_domain ON platform.request (serial, (args->>'domain'), requested_at) WHERE counts;
CREATE INDEX request_of_operator ON platform.request (requested_by, requested_at)
    WHERE counts AND state <> 'failed' AND args->'content' IS DISTINCT FROM '{}';

-- The same for many devices, at a pace (demo/batches.py).
CREATE TABLE platform.batch (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    action      platform.request_kind NOT NULL CHECK (action IN ('release', 'hold', 'block', 'unblock')),
    reason      text NOT NULL,
    per_second  integer NOT NULL CHECK (per_second > 0),
    created_by  text NOT NULL REFERENCES platform.operator,
    created_at  timestamptz NOT NULL DEFAULT now(),
    -- `told` is only to hold or to shut out: to be quiet. Then `going`: the rules are narrower, and the connections end.
    state       text NOT NULL DEFAULT 'waiting' CHECK (state IN ('waiting', 'told', 'going', 'done', 'ended')),
    stage_at    timestamptz NOT NULL DEFAULT now(),     -- since when it is told, or going
    ended_by    text REFERENCES platform.operator,
    finished_at timestamptz,
    CHECK ((finished_at IS NULL) = (state IN ('waiting', 'told', 'going'))),
    -- A hold counts for all from its beginning: to undo it is to release them.
    CHECK (ended_by IS NULL OR action IN ('release', 'unblock'))
);
CREATE TABLE platform.batch_device (
    batch    bigint NOT NULL REFERENCES platform.batch ON DELETE CASCADE,
    serial   platform.serial NOT NULL REFERENCES platform.device,
    position integer NOT NULL,
    state    text NOT NULL DEFAULT 'waiting' CHECK (state IN ('waiting', 'done', 'failed', 'skipped')),
    result   text,
    done_at  timestamptz,
    PRIMARY KEY (batch, serial),
    UNIQUE (batch, position)
);

-- The whole fleet held with one switch (demo/fleet.py). While one of these isn't lifted, no device has a released one's rights,
-- whatever its access says: that stays as it is, for afterwards. broker.rules() reads it, so it counts without the worker.
CREATE TABLE platform.fleet_hold (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    reason      text NOT NULL,
    held_by     text NOT NULL REFERENCES platform.operator,
    held_at     timestamptz NOT NULL DEFAULT now(),
    -- The worker tells the devices before, so that they stop by themselves, and are not refused.
    counts_from timestamptz NOT NULL DEFAULT now() + interval '2 seconds',
    lifted_by   text REFERENCES platform.operator,
    lift_reason text,
    per_second  integer CHECK (per_second > 0),         -- so many devices are told `stored` then
    lifted_at   timestamptz,
    rollouts_stopped boolean NOT NULL DEFAULT false,    -- once: who continues one meanwhile has a reason
    restored_at timestamptz,                            -- all that were connected are told, or a new hold came first
    CHECK (num_nulls(lifted_by, lift_reason, per_second, lifted_at) IN (0, 4)),
    CHECK (restored_at IS NULL OR lifted_at IS NOT NULL)
);
CREATE UNIQUE INDEX one_fleet_hold ON platform.fleet_hold ((true)) WHERE lifted_at IS NULL;
CREATE FUNCTION platform.lift_once() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.lifted_at IS NOT NULL THEN
        RAISE EXCEPTION 'this hold is lifted already' USING ERRCODE = 'check_violation';
    END IF;
    NEW.lifted_at := now();
    RETURN NEW;
END $$;
CREATE TRIGGER lift_once BEFORE UPDATE OF lifted_by, lift_reason, per_second ON platform.fleet_hold
    FOR EACH ROW EXECUTE FUNCTION platform.lift_once();
-- In the audit by the database itself: the web part can't leave it out.
CREATE FUNCTION platform.fleet_hold_in_audit() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    INSERT INTO platform.audit (actor, action, detail) SELECT
        CASE WHEN TG_OP = 'INSERT' THEN NEW.held_by ELSE NEW.lifted_by END,
        CASE WHEN TG_OP = 'INSERT' THEN 'fleet_held' ELSE 'fleet_lifted' END,
        jsonb_build_object('hold', NEW.id, 'reason', CASE WHEN TG_OP = 'INSERT' THEN NEW.reason ELSE NEW.lift_reason END);
    RETURN NEW;
END $$;
CREATE TRIGGER in_audit AFTER INSERT OR UPDATE OF lifted_by ON platform.fleet_hold
    FOR EACH ROW EXECUTE FUNCTION platform.fleet_hold_in_audit();

CREATE TABLE platform.command (
    id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    serial       platform.serial NOT NULL REFERENCES platform.device,
    body         jsonb NOT NULL,            -- without its id, which is this row's
    created_by   text NOT NULL REFERENCES platform.operator,
    created_at   timestamptz NOT NULL DEFAULT now(),
    expires_at   timestamptz NOT NULL,
    state        text NOT NULL DEFAULT 'waiting' CHECK (state IN ('waiting', 'sent', 'answered', 'expired')),
    attempts     integer NOT NULL DEFAULT 0,
    next_try_at  timestamptz NOT NULL DEFAULT now(),
    answer       jsonb,
    answered_at  timestamptz,
    CHECK (expires_at > created_at),
    CHECK ((state = 'answered') = (answer IS NOT NULL))
);
CREATE INDEX command_open ON platform.command (next_try_at) WHERE state IN ('waiting', 'sent');
CREATE INDEX command_by_operator ON platform.command (created_by, created_at);      -- for the limits, below
CREATE INDEX command_of_device ON platform.command (serial, created_at);

-- Who may ask for what is checked here too, not only in the web part's code.
CREATE FUNCTION platform.check_authority() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    asks text;
    who record;     -- the rights only: the worker may not read the passwords' hashes
    allowed boolean;
BEGIN
    IF TG_TABLE_NAME = 'request' THEN
        asks := NEW.requested_by;
        SELECT can_operate, can_release, can_maintain INTO who FROM platform.operator WHERE name = asks;
        allowed := CASE WHEN NEW.kind IN ('release', 'block', 'unblock', 'move') THEN who.can_release ELSE who.can_operate END;
    ELSIF TG_TABLE_NAME = 'batch' THEN
        asks := CASE WHEN TG_OP = 'INSERT' THEN NEW.created_by ELSE NEW.ended_by END;
        SELECT can_operate, can_release, can_maintain INTO who FROM platform.operator WHERE name = asks;
        allowed := CASE WHEN NEW.action = 'hold' THEN who.can_operate ELSE who.can_release END;
    ELSIF TG_TABLE_NAME = 'fleet_hold' THEN
        asks := CASE WHEN TG_OP = 'INSERT' THEN NEW.held_by ELSE NEW.lifted_by END;
        SELECT can_operate, can_release, can_maintain INTO who FROM platform.operator WHERE name = asks;
        allowed := CASE WHEN TG_OP = 'INSERT' THEN who.can_operate ELSE who.can_release END;
    ELSIF TG_TABLE_NAME = 'rollout_decision' THEN
        asks := NEW.decided_by;
        SELECT can_operate, can_release, can_maintain INTO who FROM platform.operator WHERE name = asks;
        allowed := who.can_maintain;
    ELSE
        asks := NEW.created_by;
        SELECT can_operate, can_release, can_maintain INTO who FROM platform.operator WHERE name = asks;
        allowed := CASE WHEN TG_TABLE_NAME = 'command' THEN who.can_operate ELSE who.can_maintain END;
    END IF;
    IF allowed IS NOT TRUE THEN
        RAISE EXCEPTION 'operator % may not do this', asks USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER authority BEFORE INSERT ON platform.request
    FOR EACH ROW EXECUTE FUNCTION platform.check_authority();
CREATE TRIGGER authority BEFORE INSERT OR UPDATE OF ended_by ON platform.batch
    FOR EACH ROW EXECUTE FUNCTION platform.check_authority();
CREATE TRIGGER authority BEFORE INSERT OR UPDATE OF lifted_by, lift_reason, per_second ON platform.fleet_hold
    FOR EACH ROW EXECUTE FUNCTION platform.check_authority();
CREATE TRIGGER authority BEFORE INSERT ON platform.command
    FOR EACH ROW EXECUTE FUNCTION platform.check_authority();

-- --- Configuration, the reconciled model ------------------------------------------
-- What the client's proof of concept keeps in memory (its class Record).

CREATE TABLE platform.config_content (
    domain text NOT NULL,
    schema integer NOT NULL,
    hash   bytea NOT NULL CHECK (length(hash) = 16),
    bytes  bytea NOT NULL,                  -- deterministic CBOR
    PRIMARY KEY (domain, schema, hash)
);

CREATE TABLE platform.config_domain (
    serial         platform.serial NOT NULL REFERENCES platform.device,
    domain         text NOT NULL,
    status         text CHECK (status IN ('ok', 'drifted', 'conflict', 'unknown_base', 'rejected',
                                          'fetching', 'pending', 'over_limit')),
    -- The device's last report of it.
    seq            bigint,
    reported       jsonb,                   -- the report's entry; its hashes in hex
    -- What we want it to have. NULL: nothing, or taken back until someone decides.
    desired_schema integer,
    desired_hash   bytea,
    -- The change on its way, sent again as it was.
    last_n         bigint NOT NULL DEFAULT 0,
    pending_n      bigint,
    pending_expect bigint[2],
    pending_msg    bytea,
    -- false: no record of any base; so the factory left the domain empty.
    base_known     boolean NOT NULL DEFAULT false,
    contradicted_n bigint,
    taken_back_n   bigint,
    -- Since when the device hasn't taken a change, and whether a person was told (demo/changes.py).
    waits_since    timestamptz,
    waits_told     boolean NOT NULL DEFAULT false,
    PRIMARY KEY (serial, domain),
    CHECK ((waits_since IS NULL) = (pending_n IS NULL)),
    CHECK (waits_since IS NOT NULL OR NOT waits_told),
    CHECK ((desired_schema IS NULL) = (desired_hash IS NULL)),
    CHECK ((pending_n IS NULL) = (pending_msg IS NULL)),
    FOREIGN KEY (domain, desired_schema, desired_hash) REFERENCES platform.config_content
);

-- The content each change number stood for; n = 0 is the factory's, kept always.
CREATE TABLE platform.config_base (
    serial platform.serial NOT NULL,
    domain text NOT NULL,
    n      bigint NOT NULL,
    schema integer NOT NULL,
    hash   bytea NOT NULL,
    PRIMARY KEY (serial, domain, n),
    FOREIGN KEY (serial, domain) REFERENCES platform.config_domain
);

CREATE TABLE platform.config_life (         -- every life seen: a late message of an old one is dropped
    serial platform.serial NOT NULL REFERENCES platform.device,
    life   bigint NOT NULL,
    seen   bigint GENERATED ALWAYS AS IDENTITY,     -- their order
    lost   integer NOT NULL DEFAULT 0,      -- local edits' events the device couldn't send
    PRIMARY KEY (serial, life)
);

CREATE TABLE platform.config_edit (         -- the device's own audit of local edits
    serial platform.serial NOT NULL,
    life   bigint NOT NULL,
    seq    bigint NOT NULL,
    event  jsonb NOT NULL,
    PRIMARY KEY (serial, life, seq),
    FOREIGN KEY (serial, life) REFERENCES platform.config_life
);

-- --- Releases of the devices' firmware ----------------------------------------------
-- Added by demo/publish.py, which checks the maker's signature. Nobody may
-- change or delete one: another content needs another version.

CREATE DOMAIN platform.version AS text
    CHECK (VALUE ~ '^(0|[1-9][0-9]{0,2})\.(0|[1-9][0-9]{0,2})\.(0|[1-9][0-9]{0,4})$');

CREATE TABLE platform.release (
    version  platform.version PRIMARY KEY,
    -- Once a device has confirmed it, no version with a lower one starts there again.
    counter  bigint NOT NULL CHECK (counter >= 0),
    added_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE platform.release_file (        -- one for each kind of device, and place in its flash
    version platform.version NOT NULL REFERENCES platform.release,
    model   text NOT NULL,                  -- as the devices it is for name themselves
    place   text NOT NULL CHECK (place IN ('A', 'B')),
    content bytea NOT NULL,
    size    integer NOT NULL GENERATED ALWAYS AS (length(content)) STORED,
    sha256  bytea NOT NULL,
    PRIMARY KEY (version, model, place),
    CHECK (sha256 = pg_catalog.sha256(content))
);
-- Not compressed, so that a piece is read without the rest of the file.
ALTER TABLE platform.release_file ALTER COLUMN content SET STORAGE EXTERNAL;

-- In the audit by the database itself: the publisher can't leave it out.
CREATE FUNCTION platform.release_in_audit() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    INSERT INTO platform.audit (actor, action, detail)
    VALUES ('publisher', 'release_added', jsonb_build_object('version', NEW.version, 'counter', NEW.counter));
    RETURN NEW;
END $$;
CREATE TRIGGER in_audit AFTER INSERT ON platform.release
    FOR EACH ROW EXECUTE FUNCTION platform.release_in_audit();

-- Whom the devices trust (docs/production.md, section 1): the platform's CAs and the gateways', from the factory by
-- demo/publish.py. That one was stolen is never taken back.
CREATE TABLE platform.ca (
    sha256    bytea PRIMARY KEY CHECK (length(sha256) = 32),        -- of its certificate
    name      text NOT NULL,
    serves    text NOT NULL CHECK (serves IN ('platform', 'gateways')),     -- whose certificates it signs
    stolen_at timestamptz                   -- when the cloud went over to another
);
CREATE FUNCTION platform.ca_stays_stolen() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF OLD.stolen_at IS NOT NULL OR NEW.stolen_at IS NULL THEN
        RAISE EXCEPTION 'a CA that was stolen stays so' USING ERRCODE = 'check_violation';
    END IF;
    INSERT INTO platform.audit (actor, action, detail)
    VALUES ('publisher', 'ca_stolen', jsonb_build_object('name', NEW.name, 'sha256', encode(NEW.sha256, 'hex')));
    RETURN NEW;
END $$;
CREATE TRIGGER stays_stolen BEFORE UPDATE ON platform.ca
    FOR EACH ROW EXECUTE FUNCTION platform.ca_stays_stolen();

-- As found in the signed files. No reference to a release: the version that devices leave the factory with isn't one.
CREATE TABLE platform.firmware_ca (
    model   text NOT NULL,
    version platform.version NOT NULL,
    ca      bytea NOT NULL REFERENCES platform.ca,
    PRIMARY KEY (model, version, ca)
);

-- By the version that the device says it runs. Unknown: one that isn't of ours, or whose CAs are in files, as the Linux devices'.
-- And one on trial: until it has confirmed the new version, it can go back to the old one and whom that trusts.
CREATE VIEW platform.device_ca AS
    SELECT d.serial, c.sha256, CASE
        WHEN g.body->'app'->'update'->>'result' = 'trial' OR NOT EXISTS (SELECT 1 FROM platform.firmware_ca f
            WHERE f.model = g.body->'platform'->>'model' AND f.version::text = g.body->'app'->>'version') THEN 'unknown'
        WHEN EXISTS (SELECT 1 FROM platform.firmware_ca f WHERE f.model = g.body->'platform'->>'model'
            AND f.version::text = g.body->'app'->>'version' AND f.ca = c.sha256) THEN 'yes'
        ELSE 'no' END AS trusts
    FROM platform.device d CROSS JOIN platform.ca c LEFT JOIN platform.registration g ON g.id = d.registration;

-- --- Maintenance: updates and restarts -------------------------------------------------

-- An update of one or more devices, `first` of them before the rest (demo/rollout.py).
CREATE TABLE platform.rollout (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    version     platform.version NOT NULL REFERENCES platform.release,
    no_way_back boolean NOT NULL DEFAULT false,     -- whoever ordered it knows that it shuts the older ones out
    first       integer NOT NULL CHECK (first > 0),
    at_once     integer NOT NULL CHECK (at_once > 0),
    wait        interval NOT NULL DEFAULT '10 min' CHECK (wait >= '0'),     -- after the first ones, for alarms to come
    order_lasts interval NOT NULL,                  -- how long each device's order waits to be sent
    created_by  text NOT NULL REFERENCES platform.operator,
    created_at  timestamptz NOT NULL DEFAULT now(),
    run_by      text NOT NULL REFERENCES platform.operator,     -- in whose name it goes on: who continued it last
    state       text NOT NULL DEFAULT 'first' CHECK (state IN ('first', 'watching', 'rest', 'stopped', 'ended', 'done')),
    watched_from timestamptz,                       -- since when it waits after the first ones
    rest_from   timestamptz,                        -- since when the rest may have it. NULL: whoever continues it begins with the first
    continued_at timestamptz,                       -- the last time. An alarm about the whole fleet from before is known
    why         text,
    finished_at timestamptz,
    CHECK (run_by = created_by OR state <> 'first' OR continued_at IS NOT NULL),
    CHECK ((state = 'watching') <= (watched_from IS NOT NULL)),
    CHECK ((finished_at IS NULL) = (state IN ('first', 'watching', 'rest', 'stopped')))
);
CREATE TABLE platform.rollout_device (
    rollout  bigint NOT NULL REFERENCES platform.rollout ON DELETE CASCADE,
    serial   platform.serial NOT NULL REFERENCES platform.device,
    position integer NOT NULL,
    passed   boolean NOT NULL DEFAULT false,        -- it went wrong, and somebody chose to go on without it
    PRIMARY KEY (rollout, serial),
    UNIQUE (rollout, position)
);
CREATE TABLE platform.rollout_decision (            -- asked for by the web part, done by the worker
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    rollout    bigint NOT NULL REFERENCES platform.rollout ON DELETE CASCADE,
    decision   text NOT NULL CHECK (decision IN ('continue', 'end')),
    decided_by text NOT NULL REFERENCES platform.operator,
    decided_at timestamptz NOT NULL DEFAULT now(),
    applied    boolean NOT NULL DEFAULT false
);
CREATE TRIGGER authority BEFORE INSERT ON platform.rollout
    FOR EACH ROW EXECUTE FUNCTION platform.check_authority();
CREATE TRIGGER authority BEFORE INSERT ON platform.rollout_decision
    FOR EACH ROW EXECUTE FUNCTION platform.check_authority();

CREATE TABLE platform.maintenance_order (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    kind        text NOT NULL CHECK (kind IN ('update', 'restart')),
    serial      platform.serial NOT NULL REFERENCES platform.device,
    version     platform.version REFERENCES platform.release,
    no_way_back boolean NOT NULL DEFAULT false,
    rollout     bigint REFERENCES platform.rollout ON DELETE CASCADE,
    created_by  text NOT NULL REFERENCES platform.operator,
    created_at  timestamptz NOT NULL DEFAULT now(),
    expires_at  timestamptz NOT NULL,               -- not sent after this
    state       text NOT NULL DEFAULT 'waiting' CHECK (state IN ('waiting', 'sent', 'taken', 'trial',
                    'installed', 'done', 'went_back', 'refused', 'failed', 'expired', 'no_word', 'cancelled')),
    attempts    integer NOT NULL DEFAULT 0,
    next_try_at timestamptz NOT NULL DEFAULT now(),
    sent_at     timestamptz,                        -- the first time
    runs_from   timestamptz,                        -- when the device first said that it runs the new version, on trial or not
    finished_at timestamptz,
    again_for   uuid REFERENCES platform.maintenance_order ON DELETE SET NULL,  -- the failed one that this repeats
    CHECK ((kind = 'update') = (version IS NOT NULL)),
    CHECK ((kind = 'update') = (rollout IS NOT NULL)),      -- no update without one
    CHECK (expires_at > created_at),
    CHECK ((finished_at IS NULL) = (state IN ('waiting', 'sent', 'taken', 'trial')))
);
CREATE UNIQUE INDEX one_open_order ON platform.maintenance_order (serial) WHERE state IN ('waiting', 'sent', 'taken', 'trial');
CREATE INDEX order_of_rollout ON platform.maintenance_order (rollout, serial, created_at);
CREATE TRIGGER authority BEFORE INSERT ON platform.maintenance_order
    FOR EACH ROW EXECUTE FUNCTION platform.check_authority();

-- An update that can't be undone needs a word that says so, from whoever orders it.
CREATE FUNCTION platform.shuts_out(serial platform.serial, version platform.version) RETURNS boolean
LANGUAGE sql STABLE AS $$
    SELECT (SELECT r.counter FROM platform.release r WHERE r.version = $2) > coalesce((
        SELECT r.counter FROM platform.device d JOIN platform.registration g ON g.id = d.registration
        JOIN platform.release r ON r.version::text = g.body->'app'->>'version' WHERE d.serial = $1), 0)
$$;
CREATE FUNCTION platform.check_no_way_back() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.kind = 'update' AND NOT NEW.no_way_back AND platform.shuts_out(NEW.serial, NEW.version) THEN
        RAISE EXCEPTION 'this version shuts the older ones out for good, and the order doesn''t say so'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER no_way_back BEFORE INSERT ON platform.maintenance_order
    FOR EACH ROW EXECUTE FUNCTION platform.check_no_way_back();

-- --- How much may be sent down -----------------------------------------------------------
-- A device limits what it obeys. This keeps us below the reference device's limits, and says how much one operator, or
-- whoever has their password or the web part, can send to all of them. Holding and shutting out have no limit. Only the
-- tables' owner may change a number, which counts at once. A kind that isn't here isn't sent.

CREATE TABLE platform.sending_limit (
    what        text PRIMARY KEY CHECK (what IN ('command', 'off', 'restart', 'update', 'rollout', 'change')),
    to_device   integer CHECK (to_device > 0),      -- at most so many to one device, by all operators together,
    device_in   interval CHECK (device_in > '0'),   -- that are open, or were within this
    by_operator integer CHECK (by_operator > 0),    -- at most so many by one operator, to all devices,
    operator_in interval CHECK (operator_in > '0'), -- within this
    then_every  interval CHECK (then_every > '0'),  -- instead of device_in: `to_device` at once, and then one each time
    CHECK ((to_device IS NULL) = (device_in IS NULL AND then_every IS NULL)),
    CHECK (device_in IS NULL OR then_every IS NULL),
    CHECK ((by_operator IS NULL) = (operator_in IS NULL))
);
INSERT INTO platform.sending_limit VALUES
    ('command', 10, '1 minute', 60, '1 minute'),
    ('off',     10, '1 minute', 60, '1 minute'),    -- apart, so that nothing else can use it up
    ('restart', 3, '3 hours', 20, '1 hour'),
    ('update',  3, '18 hours', NULL, NULL),         -- one device's part of a rollout
    ('rollout', NULL, NULL, 3, '1 hour');
INSERT INTO platform.sending_limit (what, to_device, then_every, by_operator, operator_in) VALUES
    ('change',  15, '10 minutes', 60, '10 minutes');    -- to a device: of one configuration domain

-- The command that takes a device to its safe state, exactly. Another product has another.
CREATE FUNCTION platform.kind_of(body jsonb) RETURNS text LANGUAGE sql IMMUTABLE AS $$
    SELECT CASE WHEN $1 = '{"do": "led", "on": false}' THEN 'off' ELSE 'command' END
$$;

-- `last_at`: when the device may have got it for the last time. NULL: never.
CREATE VIEW platform.sent_down AS
    SELECT platform.kind_of(body) AS what, serial, created_by, created_at,
           CASE WHEN state IN ('waiting', 'sent') THEN 'infinity' WHEN attempts > 0 THEN coalesce(answered_at, expires_at) END AS last_at
    FROM platform.command
    UNION ALL
    SELECT kind, serial, created_by, created_at,
           CASE WHEN finished_at IS NULL THEN 'infinity' WHEN sent_at IS NOT NULL THEN finished_at END
    FROM platform.maintenance_order
    UNION ALL
    SELECT 'rollout', NULL, created_by, created_at, NULL FROM platform.rollout;

-- Why one more would be too much for the device, or NULL.
CREATE FUNCTION platform.too_many_for(serial platform.serial, what text) RETURNS text
LANGUAGE sql SET search_path = pg_catalog, pg_temp SET intervalstyle = 'postgres_verbose' AS $$
    SELECT format('Too many: %s gets at most %s of "%s" in %s. Wait', $1, l.to_device, l.what, ltrim(l.device_in::text, '@ '))
    FROM platform.sending_limit l WHERE l.what = $2 AND l.to_device <= (SELECT count(*) FROM platform.sent_down s
        WHERE s.serial = $1 AND s.what = $2 AND s.last_at > clock_timestamp() - l.device_in)
$$;
-- One after the other, each seeing those before it. Otherwise many at the same moment would each be the first.
CREATE FUNCTION platform.one_by_one() RETURNS void LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF current_setting('transaction_isolation') <> 'read committed' THEN
        RAISE EXCEPTION 'only in a transaction that sees what others have sent' USING ERRCODE = 'insufficient_privilege';
    END IF;
    PERFORM pg_advisory_xact_lock(2);       -- 1 is demo/publish.py's
END $$;
CREATE FUNCTION platform.check_sending() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp SET intervalstyle = 'postgres_verbose' AS $$
DECLARE
    asked text;
    most  platform.sending_limit;
    whose text := 'by_operator';
    why   text;
BEGIN
    IF TG_TABLE_NAME = 'command' THEN
        asked := platform.kind_of(NEW.body);
    ELSIF TG_TABLE_NAME = 'rollout' THEN
        asked := 'rollout';
    ELSE
        asked := NEW.kind;
    END IF;
    IF asked <> 'update' THEN       -- those are the worker's alone, and one_open_order keeps two from one device
        PERFORM platform.one_by_one();
    END IF;
    NEW.created_at := clock_timestamp();        -- not the transaction's beginning, which may be long ago
    SELECT * INTO STRICT most FROM platform.sending_limit l WHERE l.what = asked;
    IF most.by_operator <= (SELECT count(*) FROM platform.sent_down s WHERE s.created_by = NEW.created_by
                            AND s.what = asked AND s.created_at > clock_timestamp() - most.operator_in) THEN
        why := format('Too many: %s may send at most %s of "%s" in %s. Wait',
                      NEW.created_by, most.by_operator, asked, ltrim(most.operator_in::text, '@ '));
    ELSIF asked <> 'rollout' THEN
        why := platform.too_many_for(NEW.serial, asked);
        whose := 'to_device';
    END IF;
    IF why IS NOT NULL THEN
        RAISE EXCEPTION '%', why USING CONSTRAINT = whose;      -- raise_exception, which nothing else here raises
    END IF;
    RETURN NEW;
END $$;
-- After `authority`, by its name: who may not do it at all is told so.
CREATE TRIGGER sending BEFORE INSERT ON platform.command
    FOR EACH ROW EXECUTE FUNCTION platform.check_sending();
CREATE TRIGGER sending BEFORE INSERT ON platform.rollout
    FOR EACH ROW EXECUTE FUNCTION platform.check_sending();
CREATE TRIGGER sending BEFORE INSERT ON platform.maintenance_order
    FOR EACH ROW EXECUTE FUNCTION platform.check_sending();

-- Each change of its configuration wears a device's flash. A device takes 20 of a domain at once, and then one each 10 minutes
-- (the client, since its release 0.11.0). It drops one too many and doesn't say so to whoever asked for it: we do, before.
-- And one operator changes only so many domains, of all devices together. What the worker couldn't do doesn't count, nor does
-- the same content asked for twice.

-- When the next one may be asked for, by the same rule: `to_device` at once, and one more after each `then_every`. NULL: at
-- any time. A week is long enough to look back: only who used up every one of 1,000 changes would gain by it.
CREATE FUNCTION platform.next_change(serial platform.serial, domain text) RETURNS timestamptz
LANGUAGE sql SET search_path = pg_catalog, pg_temp AS $$
    WITH counted AS (
        SELECT r.requested_at AS at, count(*) OVER (ORDER BY r.requested_at DESC, r.id DESC) AS so_many_since
        FROM platform.request r WHERE r.serial = $1 AND r.args->>'domain' = $2 AND r.counts AND r.state <> 'failed'
            AND r.requested_at > clock_timestamp() - interval '7 days'
    )
    SELECT max(c.at + (c.so_many_since - l.to_device + 1) * l.then_every)
    FROM counted c, platform.sending_limit l WHERE l.what = 'change'
$$;
-- When this operator may ask for the next one, for whichever device: `by_operator` within `operator_in`. NULL: at any time,
-- also if there is no number.
CREATE FUNCTION platform.next_change_by(operator text) RETURNS timestamptz
LANGUAGE sql SET search_path = pg_catalog, pg_temp AS $$
    SELECT r.requested_at + l.operator_in FROM platform.sending_limit l, platform.request r
    WHERE l.what = 'change' AND r.requested_by = $1 AND r.counts AND r.state <> 'failed'
        AND r.args->'content' IS DISTINCT FROM '{}' AND r.requested_at > clock_timestamp() - l.operator_in
    ORDER BY r.requested_at DESC, r.id DESC
    OFFSET (SELECT o.by_operator - 1 FROM platform.sending_limit o WHERE o.what = 'change') LIMIT 1
$$;
CREATE FUNCTION platform.check_changes() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp SET intervalstyle = 'postgres_verbose' SET timezone = 'UTC' AS $$
DECLARE
    most        platform.sending_limit;
    before      record;
    of_device   timestamptz;
    of_operator timestamptz;
    may_at      timestamptz;
    why         text;
BEGIN
    PERFORM platform.one_by_one();
    NEW.requested_at := clock_timestamp();
    SELECT * INTO STRICT most FROM platform.sending_limit l WHERE l.what = 'change';
    SELECT r.kind, r.args->'content' AS content INTO before FROM platform.request r
        WHERE r.serial = NEW.serial AND r.args->>'domain' = NEW.args->>'domain' AND r.counts AND r.state <> 'failed'
        ORDER BY r.requested_at DESC, r.id DESC LIMIT 1;
    NEW.counts := (NEW.kind, before.kind) IS DISTINCT FROM ('configure', 'configure')
        OR NEW.args->'content' IS DISTINCT FROM before.content;
    -- The empty map is off, or the built-in values. The device always takes it, and nobody may use up the way to it. It
    -- counts for the device, whose flash it wears, and not for the operator, who may hold every device anyway.
    IF NEW.args->'content' IS NOT DISTINCT FROM '{}' THEN
        RETURN NEW;
    END IF;
    of_device := platform.next_change(NEW.serial, NEW.args->>'domain');
    of_operator := platform.next_change_by(NEW.requested_by);
    may_at := greatest(of_device, of_operator);         -- whoever waits until then may, by both
    IF may_at > NEW.requested_at THEN
        why := CASE WHEN of_operator = may_at THEN
            format('%s may send at most %s changes in %s', NEW.requested_by, most.by_operator, ltrim(most.operator_in::text, '@ '))
            ELSE format('%s gets at most %s changes of "%s" at once, and then one each %s',
                        NEW.serial, most.to_device, NEW.args->>'domain', ltrim(most.then_every::text, '@ ')) END;
        RAISE EXCEPTION 'Too many: %. Wait % min, until % UTC', why,
            ceil(extract(epoch FROM may_at - NEW.requested_at) / 60)::integer, to_char(may_at + interval '59.999999 s', 'HH24:MI')
            USING CONSTRAINT = CASE WHEN of_operator = may_at THEN 'by_operator' ELSE 'to_device' END;
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER sending BEFORE INSERT ON platform.request
    FOR EACH ROW WHEN (NEW.kind IN ('configure', 'resolve', 'live')) EXECUTE FUNCTION platform.check_changes();

-- --- What people must see -----------------------------------------------------------

CREATE TABLE platform.alarm (
    id        bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    serial    text NOT NULL,                -- as claimed: it may be no device of ours
    kind      text NOT NULL,
    detail    text NOT NULL,
    count     integer NOT NULL DEFAULT 1,
    opened_at timestamptz NOT NULL DEFAULT now(),
    began_at  timestamptz NOT NULL DEFAULT now(),   -- later than opened_at, if it was over and came again before somebody closed it
    last_at   timestamptz NOT NULL DEFAULT now(),
    closed_at timestamptz,
    closed_by text REFERENCES platform.operator
);
CREATE UNIQUE INDEX alarm_open ON platform.alarm (serial, kind) WHERE closed_at IS NULL;
CREATE INDEX alarm_since ON platform.alarm (serial, began_at);      -- for the rollouts, closed or not

CREATE TABLE platform.audit (               -- added to, never changed: see the grants
    id     bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    at     timestamptz NOT NULL DEFAULT now(),
    actor  text NOT NULL,                   -- an operator, or 'worker'
    action text NOT NULL,
    serial text,
    detail jsonb NOT NULL DEFAULT '{}'
);

CREATE INDEX audit_serial ON platform.audit (serial, id);

-- An operator who wants to send more than one may: a script with a fault, or somebody else with the password. Others must see it.
-- An alarm for each operator: no device's serial number begins with `*`. By the database, as the web part may make none.
CREATE FUNCTION platform.tell_of_operator() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    INSERT INTO platform.alarm AS a (serial, kind, detail)
    SELECT '*' || o.name, 'operator_limit', left(NEW.detail->>'why', 400) || '. Is it a script, or somebody else with the password?'
    FROM platform.operator o WHERE o.name = NEW.actor
    ON CONFLICT (serial, kind) WHERE closed_at IS NULL
    DO UPDATE SET count = a.count + 1, last_at = now(), detail = excluded.detail;
    RETURN NEW;
END $$;
CREATE TRIGGER tell_of_operator AFTER INSERT ON platform.audit
    FOR EACH ROW WHEN (NEW.action = 'too_many_refused' AND NEW.detail->>'limit' = 'by_operator')
    EXECUTE FUNCTION platform.tell_of_operator();

CREATE TABLE platform.presence (            -- connections and takeovers, for the alarms; kept a day
    serial platform.serial NOT NULL,
    event  text NOT NULL CHECK (event IN ('connected', 'taken_over')),
    at     timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX presence_recent ON platform.presence (serial, event, at);

CREATE TABLE platform.restart (             -- the devices', as far as we can tell; kept a day (demo/restarts.py)
    id      bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    serial  platform.serial NOT NULL,
    at      timestamptz NOT NULL DEFAULT now(),
    reason  text NOT NULL CHECK (reason IN ('power_on', 'reset', 'brownout', 'update', 'unknown', 'watchdog', 'fault', 'silence')),
    n       integer NOT NULL CHECK (n > 0),     -- more than one: those before the last never registered
    version text NOT NULL DEFAULT '',       -- what it ran then. Its word, like the rest
    via     platform.serial                 -- the gateway whose word it is. NULL: its own
);
CREATE INDEX restart_by_device ON platform.restart (serial, id DESC);
CREATE INDEX restart_by_age ON platform.restart (at);

CREATE TABLE platform.traffic (             -- how much each device sends, added up once a minute (demo/traffic.py)
    serial   platform.serial PRIMARY KEY REFERENCES platform.device,
    day      date NOT NULL DEFAULT (now() AT TIME ZONE 'UTC')::date,
    messages bigint NOT NULL,               -- on that day
    bytes    bigint NOT NULL,
    busy     integer NOT NULL               -- minutes with too much, without a calm one between
);

CREATE TABLE platform.worker (              -- one row: the worker's sign of life
    one     boolean PRIMARY KEY DEFAULT true CHECK (one),
    beat_at timestamptz NOT NULL,
    broker  boolean NOT NULL,               -- connected to it
    broker_at timestamptz,                  -- the last beat at which it was
    since   timestamptz NOT NULL            -- we have heard the devices since then, but for less than an hour at a time
);

-- --- Telemetry ---------------------------------------------------------------------

CREATE TABLE telemetry.reading (
    serial      text NOT NULL,
    received_at timestamptz NOT NULL,       -- ours: the device's messages carry no time
    at          timestamptz NOT NULL,       -- the same. Of a site's device: when its gateway got it, which is that one's word
    name        text NOT NULL,
    value       double precision            -- NULL: the device tried, and the reading failed
);
CREATE INDEX reading_by_device ON telemetry.reading (serial, name, at DESC);
CREATE INDEX reading_by_age ON telemetry.reading USING brin (received_at);

CREATE TABLE telemetry.site_reading (       -- the names of those that came in batches, so that each counts once: docs/site.md
    gateway     text NOT NULL,
    store       bytea NOT NULL,
    seq         bigint NOT NULL,
    digest      bytea NOT NULL,             -- of all that it says: the same name with another content is a copy's
    received_at timestamptz NOT NULL,
    -- Why it doesn't count. NULL: it does, and is in telemetry.reading. The rest is for those that don't.
    apart       text CHECK (apart IN ('not_of_the_site', 'held', 'unreadable')),
    topic       text,
    at          timestamptz,
    payload     bytea,                      -- as the device sent it: untrusted. NULL: too many others came after it
    PRIMARY KEY (gateway, store, seq),
    CHECK ((apart IS NULL) = (topic IS NULL) AND (apart IS NOT NULL OR payload IS NULL))
);
CREATE INDEX site_reading_by_age ON telemetry.site_reading USING brin (received_at);
CREATE INDEX site_reading_apart ON telemetry.site_reading (gateway, received_at) WHERE apart IS NOT NULL;

CREATE TABLE telemetry.health_report (      -- docs/health.md
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    serial      text NOT NULL,
    received_at timestamptz NOT NULL,
    body        jsonb NOT NULL              -- as the device sent it: untrusted
);
CREATE INDEX health_report_by_device ON telemetry.health_report (serial, id DESC);

-- --- The broker's rules --------------------------------------------------------------
-- EMQX asks this at each publish and subscription (broker/emqx.conf). What it
-- doesn't answer is denied. `zone` is the listener's, which the client can't
-- choose: a device named 'worker' is still in the zone 'devices'. While the fleet
-- is held, a released device has a limited one's rights.

CREATE FUNCTION broker.rules(zone text, name text)
RETURNS TABLE (permission text, action text, topic text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    SELECT 'allow', r.action, r.topic
    FROM (SELECT CASE WHEN d.access = 'released' AND EXISTS (SELECT 1 FROM platform.fleet_hold f
            WHERE f.lifted_at IS NULL AND f.counts_from <= now()) THEN 'limited' ELSE coalesce(d.access::text, 'limited') END
        FROM (VALUES ($2)) AS n(name) LEFT JOIN platform.device d ON d.serial::text = n.name) AS a(access)
    CROSS JOIN LATERAL (VALUES
        ('limited',  'publish',   'd2c/' || $2 || '/register'),
        ('limited',  'publish',   'd2c/' || $2 || '/cfg/#'),
        ('limited',  'publish',   'd2c/' || $2 || '/health'),
        ('limited',  'publish',   'd2c/' || $2 || '/fw/get'),
        ('limited',  'subscribe', 'c2d/' || $2 || '/#'),
        ('released', 'publish',   'd2c/' || $2 || '/#'),
        ('released', 'subscribe', 'c2d/' || $2 || '/#')
    ) AS r(access, action, topic)
    WHERE $1 = 'devices' AND r.access = a.access AND $2 ~ '^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$'
    UNION ALL
    SELECT 'allow', b.action, b.topic
    FROM (VALUES ('subscribe', 'd2c/#'), ('subscribe', '$SYS/brokers/+/clients/#'),
        ('subscribe', 'demo/refused'), ('publish', 'c2d/#')) AS b(action, topic)
    WHERE $1 = 'backend' AND $2 = 'worker'
$$;

-- --- Who may do what -------------------------------------------------------------------
-- The passwords are set at the first start.

CREATE ROLE demo_worker LOGIN;
CREATE ROLE demo_web LOGIN;
CREATE ROLE demo_emqx LOGIN;
CREATE ROLE demo_publisher LOGIN;

REVOKE ALL ON FUNCTION broker.rules FROM PUBLIC;
GRANT USAGE ON SCHEMA broker TO demo_emqx;
GRANT EXECUTE ON FUNCTION broker.rules TO demo_emqx;

GRANT USAGE ON SCHEMA platform, telemetry TO demo_worker, demo_web;
GRANT SELECT ON ALL TABLES IN SCHEMA platform, telemetry TO demo_worker, demo_web;
REVOKE SELECT ON platform.release_file FROM demo_web;       -- it shows them, and doesn't hand them out
GRANT SELECT (version, model, place, size, sha256) ON platform.release_file TO demo_web;
GRANT USAGE ON SCHEMA platform TO demo_publisher;
GRANT SELECT (version, counter), INSERT (version, counter) ON platform.release TO demo_publisher;
GRANT SELECT (version, model, place, sha256), INSERT (version, model, place, content, sha256) ON platform.release_file TO demo_publisher;
GRANT SELECT, INSERT (sha256, name, serves), UPDATE (stolen_at) ON platform.ca TO demo_publisher;
GRANT SELECT, INSERT ON platform.firmware_ca TO demo_publisher;
REVOKE SELECT ON platform.session, platform.operator FROM demo_worker;
GRANT SELECT (name, can_operate, can_release, can_maintain) ON platform.operator TO demo_worker;

GRANT INSERT, UPDATE ON platform.device, platform.registration, platform.config_content,
    platform.config_domain, platform.config_life, platform.alarm, platform.worker, platform.site_state,
    platform.traffic TO demo_worker;
GRANT INSERT, UPDATE, DELETE ON platform.config_base TO demo_worker;
GRANT DELETE ON platform.config_domain TO demo_worker;
GRANT INSERT ON platform.config_edit, platform.audit, platform.presence, platform.restart TO demo_worker;
GRANT DELETE ON platform.registration, platform.presence, platform.restart, platform.command, platform.alarm TO demo_worker;
GRANT UPDATE (state, result, finished_at) ON platform.request TO demo_worker;
GRANT UPDATE (state, stage_at, finished_at), DELETE ON platform.batch TO demo_worker;
GRANT UPDATE (state, result, done_at) ON platform.batch_device TO demo_worker;
GRANT UPDATE (rollouts_stopped, restored_at) ON platform.fleet_hold TO demo_worker;
GRANT UPDATE (state, attempts, next_try_at, answer, answered_at) ON platform.command TO demo_worker;
GRANT UPDATE (state, why, run_by, watched_from, rest_from, continued_at, finished_at), DELETE ON platform.rollout TO demo_worker;
GRANT UPDATE (passed) ON platform.rollout_device TO demo_worker;
GRANT UPDATE (applied) ON platform.rollout_decision TO demo_worker;
GRANT INSERT (kind, serial, version, no_way_back, rollout, created_by, expires_at, again_for), DELETE,
    UPDATE (state, attempts, next_try_at, sent_at, runs_from, finished_at) ON platform.maintenance_order TO demo_worker;
GRANT INSERT, DELETE ON telemetry.reading, telemetry.health_report TO demo_worker;
GRANT INSERT, UPDATE (payload), DELETE ON telemetry.site_reading TO demo_worker;
GRANT UPDATE (by_store, live_until) ON platform.site TO demo_worker;
GRANT INSERT (serial, site, released), UPDATE (until) ON platform.device_time TO demo_worker;

GRANT INSERT (kind, serial, args, requested_by) ON platform.request TO demo_web;
GRANT INSERT (action, reason, per_second, created_by), UPDATE (ended_by) ON platform.batch TO demo_web;
GRANT INSERT (batch, serial, position) ON platform.batch_device TO demo_web;
GRANT INSERT (reason, held_by), UPDATE (lifted_by, lift_reason, per_second) ON platform.fleet_hold TO demo_web;
GRANT INSERT (serial, body, created_by, expires_at) ON platform.command TO demo_web;
-- Restarts only: an update is a rollout, and its orders are the worker's.
GRANT INSERT (kind, serial, created_by, expires_at) ON platform.maintenance_order TO demo_web;
GRANT INSERT (version, no_way_back, first, at_once, wait, order_lasts, created_by, run_by) ON platform.rollout TO demo_web;
GRANT INSERT (rollout, serial, position) ON platform.rollout_device TO demo_web;
GRANT INSERT (rollout, decision, decided_by) ON platform.rollout_decision TO demo_web;
GRANT INSERT, DELETE ON platform.session TO demo_web;
GRANT INSERT ON platform.audit TO demo_web;
GRANT UPDATE (closed_at, closed_by) ON platform.alarm TO demo_web;
