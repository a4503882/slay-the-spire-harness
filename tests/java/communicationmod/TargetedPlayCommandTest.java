package communicationmod;

import java.util.ArrayList;

// Minimal public game-state stubs; Python inserts the production play method.
public final class TargetedPlayCommandTest {
    private static int cases;

    static final class AbstractCard {
        enum CardTarget { ENEMY, SELF_AND_ENEMY, SELF, ALL_ENEMY }
        CardTarget target;
        boolean allowed = true;
        AbstractCard(CardTarget target) { this.target = target; }
        boolean canUse(Player player, AbstractMonster monster) { return allowed; }
    }
    static final class AbstractMonster {
        float drawX;
        AbstractMonster(float drawX) { this.drawX = drawX; }
    }
    static final class Hand {
        ArrayList<AbstractCard> group = new ArrayList<>();
        int size() { return group.size(); }
    }
    static final class Player {
        Hand hand = new Hand();
        float drawX = 500;
        boolean flipHorizontal;
        boolean surrounded = true;
        boolean hasPower(String id) { return surrounded && "Surrounded".equals(id); }
    }
    static final class Monsters {
        ArrayList<AbstractMonster> monsters = new ArrayList<>();
    }
    static final class Room { Monsters monsters = new Monsters(); }
    static final class Manager { ArrayList<CardQueueItem> cardQueue = new ArrayList<>(); }
    static final class AbstractDungeon {
        static Player player;
        static Room room;
        static Manager actionManager;
        static Room getCurrRoom() { return room; }
    }
    static final class CardQueueItem {
        AbstractCard card;
        AbstractMonster target;
        boolean facingAtQueue;
        CardQueueItem(AbstractCard card, AbstractMonster target) {
            this.card = card;
            this.target = target;
            facingAtQueue = AbstractDungeon.player.flipHorizontal;
        }
    }

    // PRODUCTION_PLAY_COMMAND

    private static void setup(AbstractCard.CardTarget target, boolean facing, boolean surrounded) {
        AbstractDungeon.player = new Player();
        AbstractDungeon.player.flipHorizontal = facing;
        AbstractDungeon.player.surrounded = surrounded;
        AbstractDungeon.player.hand.group.add(new AbstractCard(target));
        AbstractDungeon.room = new Room();
        AbstractDungeon.room.monsters.monsters.add(new AbstractMonster(100));
        AbstractDungeon.room.monsters.monsters.add(new AbstractMonster(900));
        AbstractDungeon.actionManager = new Manager();
    }

    private static void play(AbstractCard.CardTarget kind, boolean facing, boolean surrounded,
                             String[] tokens, boolean expectedFacing, int expectedTarget) throws Exception {
        setup(kind, facing, surrounded);
        executePlayCommand(tokens);
        if (AbstractDungeon.actionManager.cardQueue.size() != 1) throw new AssertionError("queue size");
        CardQueueItem queued = AbstractDungeon.actionManager.cardQueue.get(0);
        AbstractMonster target = expectedTarget < 0 ? null : AbstractDungeon.room.monsters.monsters.get(expectedTarget);
        if (queued.card != AbstractDungeon.player.hand.group.get(0) || queued.target != target)
            throw new AssertionError("wrong card or target queued");
        if (queued.facingAtQueue != expectedFacing || AbstractDungeon.player.flipHorizontal != expectedFacing)
            throw new AssertionError("wrong facing before queue insertion");
        cases++;
    }

    private static void reject(String[] tokens, boolean allowed) throws Exception {
        setup(AbstractCard.CardTarget.ENEMY, false, true);
        AbstractDungeon.player.hand.group.get(0).allowed = allowed;
        try {
            executePlayCommand(tokens);
            throw new AssertionError("expected rejected command");
        } catch (InvalidCommandException expected) {
            if (AbstractDungeon.player.flipHorizontal || !AbstractDungeon.actionManager.cardQueue.isEmpty())
                throw new AssertionError("rejected command changed facing or queued card");
        }
        cases++;
    }

    public static void main(String[] args) throws Exception {
        play(AbstractCard.CardTarget.ENEMY, false, true, new String[]{"play", "1", "0"}, true, 0);
        play(AbstractCard.CardTarget.ENEMY, true, true, new String[]{"play", "1", "1"}, false, 1);
        play(AbstractCard.CardTarget.SELF_AND_ENEMY, false, true, new String[]{"play", "1", "0"}, true, 0);
        play(AbstractCard.CardTarget.SELF_AND_ENEMY, true, true, new String[]{"play", "1", "1"}, false, 1);
        play(AbstractCard.CardTarget.SELF, true, true, new String[]{"play", "1"}, true, -1);
        play(AbstractCard.CardTarget.ALL_ENEMY, false, true, new String[]{"play", "1"}, false, -1);
        play(AbstractCard.CardTarget.SELF, false, true, new String[]{"play", "1", "0"}, false, -1);
        play(AbstractCard.CardTarget.ENEMY, false, false, new String[]{"play", "1", "0"}, false, 0);
        play(AbstractCard.CardTarget.ENEMY, true, false, new String[]{"play", "1", "1"}, true, 1);
        reject(new String[]{"play", "1"}, true);
        reject(new String[]{"play", "2", "0"}, true);
        reject(new String[]{"play", "1", "2"}, true);
        reject(new String[]{"play", "1", "bad"}, true);
        reject(new String[]{"play", "1", "0"}, false);
        System.out.println("TARGETED_PLAY_TESTS=PASS CASES=" + cases);
    }
}
