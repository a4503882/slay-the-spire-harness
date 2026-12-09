package communicationmod;

import java.util.ArrayList;
import java.util.HashMap;

public class CodexChoiceStateTest {
    static class CodexAction {}
    static class AbstractCard {}
    static class AbstractGameEffect {}
    static class ShowCardAndAddToDrawPileEffect extends AbstractGameEffect {}
    static class ActionManager { Object currentAction; }
    static class CardRewardScreen { ArrayList<AbstractCard> rewardGroup = new ArrayList<>(); }
    static class AbstractDungeon {
        static ActionManager actionManager = new ActionManager();
        static CardRewardScreen cardRewardScreen = new CardRewardScreen();
        static ArrayList<AbstractGameEffect> effectList, effectsQueue, topLevelEffects, topLevelEffectsQueue;
    }
    static class ChoiceScreenUtils {
        static boolean isBowlAvailable() { return false; }
        static boolean isCardRewardSkipAvailable() { return true; }
    }
    private static Object convertCardToJson(AbstractCard card) { return "visible_card"; }

    // PRODUCTION_CARD_REWARD
    // PRODUCTION_PENDING_DRAW_EFFECT

    private static void check(boolean value) {
        if (!value) throw new AssertionError();
    }
    public static void main(String[] args) {
        AbstractDungeon.cardRewardScreen.rewardGroup.add(new AbstractCard());
        AbstractDungeon.actionManager.currentAction = new CodexAction();
        HashMap<String, Object> reward = getCardRewardState();
        check("nilrys_codex".equals(reward.get("source")));
        check(((ArrayList<?>)reward.get("cards")).size() == 1);
        AbstractDungeon.actionManager.currentAction = new Object();
        check(!getCardRewardState().containsKey("source"));
        AbstractDungeon.actionManager.currentAction = null;
        check(!getCardRewardState().containsKey("source"));
        check(!hasPendingDrawPileObtainEffect());
        ArrayList<AbstractGameEffect> effects = new ArrayList<>();
        effects.add(new AbstractGameEffect());
        AbstractDungeon.effectList = effects;
        check(!hasPendingDrawPileObtainEffect());
        effects.add(new ShowCardAndAddToDrawPileEffect());
        check(hasPendingDrawPileObtainEffect());
        AbstractDungeon.effectList = null;
        AbstractDungeon.effectsQueue = effects;
        check(hasPendingDrawPileObtainEffect());
        AbstractDungeon.effectsQueue = null;
        AbstractDungeon.topLevelEffects = effects;
        check(hasPendingDrawPileObtainEffect());
        AbstractDungeon.topLevelEffects = null;
        AbstractDungeon.topLevelEffectsQueue = effects;
        check(hasPendingDrawPileObtainEffect());
        System.out.println("CODEX_BRIDGE_TESTS=PASS");
    }
}
