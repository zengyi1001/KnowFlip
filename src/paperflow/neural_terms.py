"""Local glosses for papers about training neural networks."""

import re

NETWORK = re.compile(
    r"\b(?:deep learning|convnets?|backpropagation|(?:neural|residual|convolutional|recurrent) "
    r"(?:networks?|nets?|layers?)|deep networks?)\b|神经网络|深度学习",
    re.IGNORECASE,
)
TRAINING = re.compile(
    r"\b(?:train(?:s|ed|ing)?|learning rate|layers?|machine learning|classifiers?|"
    r"gradient descent|attention mechanism|convolutional|backpropagation)\b|训练|学习率|反向传播",
    re.IGNORECASE,
)


def neural_context(text):
    return bool(NETWORK.search(text) and TRAINING.search(text))


GLOSSES = {
    "classifier": "分类器",
    "convolution": "卷积",
    "convolutional": "卷积的",
    "dataset": "数据集",
    "generalization": "泛化",
    "generalisation": "泛化",
    "overfitting": "过拟合",
    "underfitting": "欠拟合",
    "backpropagation": "反向传播",
    "iteration": "迭代",
    "optimizer": "优化器",
    "optimiser": "优化器",
    "regularization": "正则化",
    "regularisation": "正则化",
    "nonlinearity": "非线性",
    "converge": "收敛",
    "residual": "残差",
    "epoch": "训练轮次，通常指遍历一次训练集",
    "dropout": "训练时随机置零部分激活值的正则化方法",
    "localization": "目标定位",
    "localisation": "目标定位",
}

# Ambiguous words need evidence within the same paragraph as well.
TRAINING_CUE = re.compile(
    r"\b(?:train(?:ed|ing)?|gradient|learning rate|iterations?|mini[- ]?batch|"
    r"backpropagation|regulari[sz]ation|activation|weight decay|hidden units?)\b",
    re.IGNORECASE,
)
OTHER_SENSE = re.compile(
    r"\b(?:patient|participant|student|school|college|survey|clinical|attrition|"
    r"follow[- ]?up|signal|sleep|eeg|geological|cosmic|historical|calendar|astronomical)s?\b",
    re.IGNORECASE,
)


def gloss(key, text):
    if key not in GLOSSES:
        return None
    if key in {"dropout", "epoch"} and (
        not TRAINING_CUE.search(text) or OTHER_SENSE.search(text)
    ):
        return None
    if key == "residual" and not re.search(
        r"\bresidual (?:learn\w*|function|block|mapping|layer|net|network|model|branch)s?\b",
        text,
        re.IGNORECASE,
    ):
        return None
    if key in {"localization", "localisation"} and not re.search(
        r"\b(?:object|image|detection|classification|bounding box|visual)\b",
        text,
        re.IGNORECASE,
    ):
        return None
    return GLOSSES[key]
